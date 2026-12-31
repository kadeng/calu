"""Claude Code's permission rules, applied to the tools of calu's own coding agent.

    "deny": ["Read(./.env)", "Bash(git push *)", "mcp__github"]    in a settings file
                      │
    a call of the agent ──► matches a deny rule ──► refused, without a checker
                        ──► the gate's checkers decide as for every call
                        ──► matches an ask rule ──► a person is asked, even if they passed it

`allow` rules have no effect here: calu's checkers judge every call, and a repository can bring
such a rule along. The rules are described in https://code.claude.com/docs/en/permissions. Where
that text leaves something open, a call matches rather than not, because a match only ever
stops a call or asks about it. The exception is a file that a shell command reads or writes
without a path the shell parser can work out (`ClaudeRules._on_command`): no `Read` or `Edit`
rule matches it, and only the gate's checkers judge the command. If the command searches a
directory, a rule matches only if it means the directory itself, not just files below it.
"""

from __future__ import annotations

import glob
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from calu.checkers.shell import command_variants, parse_command

TOOL_NAMES: Mapping[str, tuple[str, ...]] = {
    "shell": ("Bash",),
    "read_file": ("Read",),
    "glob_files": ("Glob", "Read"),
    "grep_files": ("Grep", "Read"),
    "edit_file": ("Edit",),
    "write_file": ("Write", "Edit"),
    "write_todos": ("TodoWrite",),
    "start_subagent": ("Agent", "Task"),
}
"""The agent's tools and the names under which Claude Code's rules mean them.

`ask_user` is missing, so no rule applies to it, also none for `AskUserQuestion`. MCP tools are
matched by their own names (`_means_mcp`)."""


@dataclass(frozen=True)
class ClaudeRule:
    """One rule of a settings file, for example `Bash(git push *)`."""

    text: str
    """The rule as the file has it."""
    source: str
    """The file, for messages."""
    base: Path
    """What a leading `/` of a path in this file stands for."""

    @cached_property
    def tool(self) -> str:
        """Name the tool the rule is about.

        Returns:
            The part before the parenthesis, for example "Bash" or "mcp__github".
        """
        return self.text.partition("(")[0].strip()

    @cached_property
    def specifier(self) -> str:
        """Say which calls of the tool the rule is about.

        Returns:
            What is in the parentheses; "" if the rule means every call.
        """
        inside = self.text.partition("(")[2].rpartition(")")[0].strip()
        return "" if inside in ("*", "**") else inside

    @cached_property
    def _command(self) -> re.Pattern[str]:
        """Translate the specifier of a Bash rule.

        Returns:
            A pattern for a whole simple command.
        """
        text = re.sub(r"['\"]", "", self.specifier)
        if text.endswith(":*"):
            text = text[:-2] + " *"
        if text.endswith(" *") and text.count("*") == 1:
            return re.compile(re.escape(text[:-2]) + r"( .*)?", re.DOTALL)
        return re.compile(".*".join(map(re.escape, text.split("*"))), re.DOTALL)

    def means_command(self, command: str) -> bool:
        """Tell whether a Bash rule means a simple command.

        Args:
            command: Its words joined by single spaces, without quotes.

        Returns:
            True if it does.
        """
        return not self.specifier or self._command.fullmatch(command) is not None

    def means_path(self, path: Path, workspace: Path, home: Path) -> bool:
        """Tell whether a Read or Edit rule means a path, much as `.gitignore` would.

        Unlike there, a rule without `/`, `./`, `~/` or `//` in front means any depth below the
        project, also if it has a slash in the middle (`src/**`).

        A rule that names a directory means everything below it. The directory the rule starts
        from is meant only if everything in it is, as with `./` or `./**`; `.*` does not mean it,
        and neither does `./*/**`, which leaves out the files directly in it.

        Args:
            path: An absolute path.
            workspace: The project directory.
            home: The user's home directory.

        Returns:
            True if it does; a leading `!` of the rule is left aside.
        """
        text = self.specifier.removeprefix("!")
        if not text:
            return True
        if text.startswith("//"):
            root, text = Path("/"), text[2:]
        elif text.startswith("~/"):
            root, text = home, text[2:]
        elif text.startswith("/"):
            root, text = self.base, text[1:]
        elif text.startswith("./"):
            root, text = workspace, text[2:]
        else:
            root, text = workspace, f"**/{text}"
        if not path.is_relative_to(root):
            return False
        names = [part for part in text.split("/") if part not in ("", ".")]
        if set(names[:-1]) <= {"**"} and set(names[-1:]) <= {"*", "**"}:
            return True
        below = path.relative_to(root)
        pattern = re.compile(
            glob.translate(text.rstrip("/"), recursive=True, include_hidden=True, seps="/")
        )
        parts = (part for part in (below, *below.parents) if part != Path())
        return any(pattern.match(part.as_posix()) for part in parts)


@dataclass(frozen=True)
class ClaudeRules:
    """The `deny` and `ask` rules of all settings files together."""

    workspace: Path
    home: Path = field(default_factory=Path.home)
    deny: Sequence[ClaudeRule] = ()
    ask: Sequence[ClaudeRule] = ()

    def denied(self, tool: str, given: Mapping[str, Any]) -> ClaudeRule | None:
        """Find a rule that forbids a call.

        Args:
            tool: The agent's tool, or an MCP tool as `mcp__<server>__<tool>`.
            given: The call's input.

        Returns:
            The rule, or None.
        """
        return self._first(self.deny, tool, given)

    def asked(self, tool: str, given: Mapping[str, Any]) -> ClaudeRule | None:
        """Find a rule that wants a person to be asked about a call.

        Args:
            tool: As for `denied`.
            given: As for `denied`.

        Returns:
            The rule, or None.
        """
        return self._first(self.ask, tool, given)

    def hides(self, path: Path) -> bool:
        """Tell whether a search has to leave a file out.

        Args:
            path: An absolute path.

        Returns:
            True if reading the file is forbidden or would have to be asked about.
        """
        return any(self._on_path(rules, "Read", path) for rules in (self.deny, self.ask))

    def _first(
        self, rules: Sequence[ClaudeRule], tool: str, given: Mapping[str, Any]
    ) -> ClaudeRule | None:
        """Find a rule of one list that means a call.

        Args:
            rules: The list.
            tool: As for `denied`.
            given: As for `denied`.

        Returns:
            The rule, or None.
        """
        if not rules:
            return None
        if tool.startswith("mcp__"):
            return next((rule for rule in rules if _means_mcp(rule, tool)), None)
        names = TOOL_NAMES.get(tool, ())
        for rule in rules:
            if rule.tool in names and not rule.specifier:
                return rule
        if tool == "shell":
            return self._on_command(rules, str(given.get("command", "")))
        if tool in ("write_todos", "start_subagent"):
            return None  # it names no file
        path = Path(str(given.get("path") or "."))
        if tool in ("edit_file", "write_file"):
            found = self._on_path(rules, "Edit", path)
            return found or self._on_path(rules, "Read", path)
        return self._on_path(rules, "Read", path) if names else None

    def _on_command(self, rules: Sequence[ClaudeRule], line: str) -> ClaudeRule | None:
        """Find a rule of one list that means a command line.

        Every simple command in it counts, also inside `$(...)` and after wrappers such as
        `timeout`, and so does every file whose path `parse_command` works out and every
        directory the command searches (`grep -r`, `rg`). A rule about some of the files below a
        searched directory, such as `Read(./secrets/**)` for a search of `secrets`, does not
        count. A path with a variable or braces (`cat $X/k`, `cat {a,b}`) and a file that a
        program opens by itself match no Read or Edit rule.

        Args:
            rules: The list.
            line: The command line.

        Returns:
            The rule, or None.
        """
        parsed = parse_command(line, self.workspace, self.home)
        commands = [line.strip(), *(v for one in parsed.commands for v in command_variants(one))]
        for rule in rules:
            if rule.tool == "Bash" and any(map(rule.means_command, commands)):
                return rule
        for used in parsed.paths:
            searched = used.search.directories if used.search else ()
            for path in filter(None, (*used.paths, *searched)):
                found = self._on_path(rules, "Read", path)
                if found is None and used.kind == "write":
                    found = self._on_path(rules, "Edit", path)
                if found is not None:
                    return found
        return None

    def _on_path(self, rules: Sequence[ClaudeRule], kind: str, path: Path) -> ClaudeRule | None:
        """Find a rule of one list that means a file.

        A rule with a leading `!` takes back an earlier one of the same settings file.

        Args:
            rules: The list.
            kind: "Read" or "Edit".
            path: The file, absolute or relative to the project; a link counts as itself and
                as what it points to.

        Returns:
            The rule, or None.
        """
        given = self.workspace / path
        forms = {Path(_normal(given)), given.resolve()}
        found: ClaudeRule | None = None
        for rule in rules:
            if rule.tool != kind:
                continue
            if not any(rule.means_path(form, self.workspace, self.home) for form in forms):
                continue
            if not rule.specifier.startswith("!"):
                found = found or rule
            elif found is not None and found.source == rule.source:
                found = None
        return found


def _means_mcp(rule: ClaudeRule, tool: str) -> bool:
    """Tell whether a rule means an MCP tool.

    Args:
        rule: The rule; like Claude Code, one with a parenthesis is passed over.
        tool: The tool, as `mcp__<server>__<tool>`.

    Returns:
        True for the tool's name, for its server's (`mcp__<server>`), and for a pattern with
        `*` that fits.
    """
    if not rule.tool.startswith("mcp__") or "(" in rule.text:
        return False
    pattern = ".*".join(map(re.escape, rule.tool.split("*")))
    return re.fullmatch(rf"{pattern}(__.*)?", tool) is not None


def _normal(path: Path) -> str:
    """Remove `.` and `..` from a path without following links.

    Args:
        path: An absolute path.

    Returns:
        The path as text.
    """
    parts: list[str] = []
    for part in path.parts[1:]:
        if part == "..":
            parts = parts[:-1]
        elif part != ".":
            parts.append(part)
    return "/" + "/".join(parts)


def rules_of(entries: Iterable[object], source: str, base: Path) -> list[ClaudeRule]:
    """Make rules of a list in a settings file.

    Args:
        entries: The list's entries; one that is no text is passed over.
        source: The file, for messages.
        base: What a leading `/` of a path in this file stands for.

    Returns:
        The rules, in order.
    """
    return [ClaudeRule(entry, source, base) for entry in entries if isinstance(entry, str)]
