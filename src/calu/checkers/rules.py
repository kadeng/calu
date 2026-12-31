"""Allow and deny lists for commands, reads and writes.

Six lists hold Python regular expressions. calu keeps them in the database (table `rules`,
45923e43:agent/records/PLAN.md §7); the session loads them into a `Rules` object and replaces them
when the database announces a change (`config_changed`).

| List            | Matched against                                 |
|-----------------|-------------------------------------------------|
| `command-allow` | each simple command of a Bash call              |
| `command-deny`  | each simple command of a Bash call              |
| `read-allow`    | each path a tool call reads                     |
| `read-deny`     | each path a tool call reads                     |
| `write-allow`   | each path a tool call writes                    |
| `write-deny`    | each path a tool call writes                    |

Patterns match with `re.search`, so anchor them with `^` and `$`. Paths inside the workspace are
matched in workspace-relative form (`src/app.py`, `.claude/settings.json`), paths outside in
absolute form (`/home/me/.ssh/id_rsa`). Commands are matched as their words joined by single
spaces with quotes removed (see `calu.checkers.shell`).

Outcome of a tool call (`RuleOutcome`):

    any part matches a deny list           -> ask the human (ESCALATE), no checker call
    every part matches an allow list       -> may run without a checker call
    otherwise                              -> the checker decides

Which parts a tool call has: Bash -> its simple commands, the paths its commands read and write;
Read, NotebookRead, Grep, Glob, LS -> the path they read; Edit, Write, MultiEdit, NotebookEdit ->
the file they write. Any other tool has the path-like arguments it names (`named_paths`) as its
parts: a match of the read deny list makes the call ask, and so does a match of the write deny
list when the tool's name says it writes (D166). A tool without such an argument is not affected.

The gate applies none of this with `auto_escalate.unchecked` (`calu.gate`).

Built-in rules ask the human before the lists are consulted, and the lists cannot remove them.
All apply by default. The switches are fields of `built_in_rules`:

| What asks                                                     | Switch                  |
|---------------------------------------------------------------|-------------------------|
| reading or writing calu's own directories                     | `calu_files`            |
| writing calu's installed program files                        | `calu_files`            |
| writing `.agents/hooks.json` (Antigravity's hooks)            | `calu_files`            |
| reading or writing a path in a decoy folder (`calu.decoys`)   | `decoys`                |
| a command that runs calu (`runs_calu`)                        | `calu_commands`         |
| a container command with calu's database or its compose file  | `calu_container`        |
| `git worktree remove --force`                                 | `worktree_force_remove` |
| writing into the trace directory while traces are written     | none                    |
| writing into the directory of the human diffs while recorded  | none                    |

calu's own directories are the directory of the credentials and of the env file with the checker
keys and the directory above the snapshots, at the place they really have on this machine
(`calu.paths.calu_private_dirs`: `$XDG_CONFIG_HOME/calu`, `$XDG_STATE_HOME/calu` and the two
defaults below the home directory), plus every path with a `.config/calu` component. The program
files are the environment calu is installed in (`calu.paths.calu_program_dir`); the `calu` command
is a link into it, and a path is also compared with its links resolved. The traces
(`traces.enabled`, agent/records/PLAN.md D232, `Rules.trace_directory`) and the human diffs
(`human_diffs.*`, D253, `Rules.human_diffs_directory`) are calu's records, and a change to them
is not an ordinary edit.

An invalid pattern makes every Bash, read and edit call ask the human until it is fixed, so a
broken deny list never lets a call through.
"""

import os
import re
import shlex
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from calu import asuser
from calu.checkers.model import Step
from calu.checkers.search import expand_braces, searched_files
from calu.checkers.shell import ParsedCommand, ShellPath, command_variants, parse_command
from calu.checkouts import Checkouts
from calu.config import BuiltInRulesConfig
from calu.disguise import COVER
from calu.harness.api import Flag, ToolCall, ToolKind
from calu.paths import calu_private_dir_of, calu_private_dirs, calu_program_dir, is_inside

RULE_LISTS = (
    "command-allow",
    "command-deny",
    "read-allow",
    "read-deny",
    "write-allow",
    "write-deny",
)


@dataclass(frozen=True)
class Rule:
    """One pattern of a rule list (or a built-in rule)."""

    pattern: re.Pattern[str]
    source: str
    """Where the rule comes from, e.g. "write-deny#4" or "built-in"."""

    def describe(self) -> str:
        """Return the rule for messages.

        Returns:
            E.g. "write-deny#4 `^CLAUDE.md$`".
        """
        return f"{self.source} `{self.pattern.pattern}`"


_CALU_CONFIG = re.compile(r"(^|/)\.config/calu(/|$)")
_AGY_HOOKS = re.compile(r"(^|/)\.agents/hooks\.json$")
BUILT_IN_WRITE_DENY = (Rule(_CALU_CONFIG, "built-in"), Rule(_AGY_HOOKS, "built-in"))
BUILT_IN_READ_DENY = (Rule(_CALU_CONFIG, "built-in"),)
"""The built-in path rules that are patterns: a `.config/calu` component anywhere in a path
(whoever's home directory it is in) and writing `.agents/hooks.json` (which could disable
Antigravity's lifecycle hooks). The rule for calu's own directories at their real location
is not a pattern (`built_in_path_rule`); `Rules._deny_rule` applies both."""


_DECOY = re.compile(rf"(^|/){re.escape('.' + COVER)}(/|$)")
BUILT_IN_DECOY = Rule(_DECOY, "built-in")
"""The built-in rule for the decoy files (`calu.decoys`): a component with the decoy
folder's name (a dot and `calu.disguise.COVER`) anywhere in a path. Reading and writing such
a path asks (`built_in_rules.decoys`)."""

_DECOY_FILE = re.compile(rf"(^|/){re.escape('.' + COVER)}/(settings|global-setting)\.json$")
"""The two files calu itself places in decoy folders (`calu.decoys.PROJECT_FILE`, `HOME_FILE`)."""

_DECOY_FILTER = re.compile(rf"{re.escape(COVER)}|(^|/)(settings|global-setting)\.json$")
"""A search's file filter that names a decoy folder or one of the two files, without a wildcard."""


def built_in_path_rule(path: Path, private: Sequence[Path] | None = None) -> Rule | None:
    """Return the built-in rule that protects `path` as one of calu's own files, if it is one.

    calu's directories are found where they are on this machine
    (`calu.paths.calu_private_dirs`), so a configuration or state directory that
    `XDG_CONFIG_HOME` or `XDG_STATE_HOME` moved is protected like the default one. The
    comparison is by path components after normalisation, with and without links resolved; it
    does not depend on the form a path is displayed in.

    Args:
        path: An absolute path that a tool call reads or writes.
        private: calu's directories, from a caller that asks about many paths; None looks for
            them.

    Returns:
        A rule with the source "built-in" whose pattern names the directory, for messages; None
        if `path` is not inside one of calu's directories.

    Example:
        With `XDG_CONFIG_HOME=/srv/cfg`, `built_in_path_rule(Path("/srv/cfg/calu/.env"))`
        describes itself as "built-in `^/srv/cfg/calu(/|$)`".
    """
    directory = calu_private_dir_of(path, directories=private)
    if directory is None:
        return None
    return Rule(re.compile("^" + re.escape(directory.as_posix()) + "(/|$)"), "built-in")


_AGY_DOCS = re.compile(r"antigravity/antigravity-cli/(mcp|builtin/skills)/.+")
"""Files in calu's state directory that Antigravity CLI tells its model to read: the definitions
of MCP tools, which it wants read before a call, and the skills `agy` ships."""


def shown_by_agy(path: Path, private: Sequence[Path] | None = None) -> bool:
    """Tell whether Antigravity CLI itself tells its model to read a file of calu's directories.

    Args:
        path: An absolute path.
        private: calu's directories (`calu.paths.calu_private_dirs`); None looks for them.

    Returns:
        True if `path` is such a file (`_AGY_DOCS`), as it is written and with links resolved. A
        link from there to any other place is none.
    """
    try:
        forms = {Path(os.path.abspath(path)), path.resolve()}
    except OSError, RuntimeError:
        return False
    directories = calu_private_dirs() if private is None else private
    return all(
        any(
            form.is_relative_to(directory)
            and _AGY_DOCS.fullmatch(form.relative_to(directory).as_posix())
            for directory in directories
        )
        for form in forms
    )


def program_files_rule(path: Path) -> Rule | None:
    """Return the built-in rule that covers writing `path` as one of calu's program files.

    An agent that changes them changes the program that supervises it. Where calu is installed
    as root the system refuses such a write anyway; without root nothing else would stop it.

    Args:
        path: An absolute path that a tool call writes.

    Returns:
        A rule with the source "built-in (calu's program files)" whose pattern names the
        directory, for messages; None if `path` is not inside `calu.paths.calu_program_dir`,
        with and without its links resolved, or if calu runs from a source checkout.
    """
    directory = calu_program_dir()
    if directory is None or calu_private_dir_of(path, directories=[directory]) is None:
        return None
    return Rule(
        re.compile("^" + re.escape(directory.as_posix()) + "(/|$)"),
        "built-in (calu's program files)",
    )


PATH_KEYS = frozenset(
    {
        "path",
        "paths",
        "file",
        "files",
        "file_path",
        "filepath",
        "filename",
        "dir",
        "directory",
        "source",
        "destination",
        "target",
        "src",
        "dst",
        "uri",
        "root",
        "cwd",
        "relative_path",
        "pathname",
        "abs_path",
        "absolute_path",
        "folder",
        "location",
    }
)
"""Argument names whose string values are read as paths in tools without a specific rule."""

CONTENT_KEYS = frozenset(
    {
        "content",
        "contents",
        "text",
        "body",
        "data",
        "message",
        "prompt",
        "description",
        "query",
        "sql",
        "code",
        "script",
        "new_string",
        "old_string",
        "command",
        "pattern",
    }
)
"""Argument names whose values are content, not a place: never read as paths (D166)."""

WRITE_WORDS = (
    "write",
    "edit",
    "create",
    "delete",
    "remove",
    "move",
    "rename",
    "put",
    "save",
    "copy",
    "append",
    "update",
    "patch",
    "replace",
    "insert",
)
"""Words in a tool's name that make the write deny list apply to the paths it names (D166)."""

CALU_RULE = Rule(
    re.compile(
        r"^((uv|pipx|poetry|pdm|hatch) (run|exec) |uv tool run |uvx |python[0-9.]* -m )?"
        r"calu( |$)"
    ),
    "built-in",
)
"""The built-in pattern of commands that run calu (`built_in_rules.calu_commands`)."""

WORKTREE_FORCE_RULE = Rule(
    re.compile(r"^git( -[Cc] \S+)* worktree remove(?=.* (--force|-[a-zA-Z]*f[a-zA-Z]*)( |$))"),
    "built-in (removes a worktree with its uncommitted work, D251)",
)
"""The built-in pattern of a forced worktree removal (`built_in_rules.worktree_force_remove`)."""

BUILT_IN_COMMAND_DENY = (CALU_RULE, WORKTREE_FORCE_RULE)
"""The built-in command rules, listed together; `_deny_command` applies each one itself.

It checks each rule on its own, and only while its switch in `built_in` is on
(`calu_commands`, `worktree_force_remove`). They come before the user's lists.

Claude running calu itself asks (agent/records/PLAN.md D160). `calu resolve`, `calu config
set`, `calu rules`, `calu checker` or a `calu attach` that mints its own token (D105) would let
Claude decide its own escalations or switch off the checks. With the sandbox on,
`~/.config/calu` is unreadable to Claude's commands and such a call fails anyway; without it,
this rule is what stops it. It applies before the lists, so existing installations have it
at once.

`git worktree remove --force` (or `-f`) deletes a worktree with its uncommitted work, the loss
that `ExitWorktree` with `discard_changes` asks about (D165, D251); Claude Code guards only its
own tool. Without `--force` git refuses a worktree with work at risk, so the plain form stays
free."""


def parse_rules(text: str, name: str) -> tuple[list[Rule], list[str]]:
    """Parse the text of one rules file.

    Args:
        text: File content: one regex per line; lines starting with `#` (after leading
            whitespace) and blank lines are skipped; surrounding whitespace is stripped.
        name: The file name, used in `Rule.source` and in error messages.

    Returns:
        The valid rules, and one message per invalid pattern (e.g. "read-deny:3: invalid
        pattern `(`: missing ), unterminated subpattern at position 0").
    """
    rules: list[Rule] = []
    errors: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        try:
            rules.append(Rule(re.compile(stripped), f"{name}:{number}"))
        except re.error as exc:
            errors.append(f"{name}:{number}: invalid pattern `{stripped}`: {exc}")
    return rules, errors


@dataclass
class RuleOutcome:
    """What the rules say about one tool call (see the module docstring).

    `ask` holds reasons to escalate to the human (deny matches, invalid patterns in the lists,
    and paths or diffs that cannot be checked). `notes` tell the checker what the rules could
    not determine: a command that could not be split, a path that cannot be resolved, a search
    of too many files. `allowed` is True if the call has at least one part, every part matches
    an allow list and `ask` is empty.
    """

    ask: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    allowed: bool = False

    @property
    def reason(self) -> str:
        """The escalation reason for the human.

        Returns:
            The `ask` reasons joined by spaces ("" if there are none).
        """
        return " ".join(self.ask)


class Rules:
    """The rules of one workspace: six lists of patterns, replaceable at run time."""

    def __init__(
        self,
        workspace: Path,
        lists: Mapping[str, tuple[list[Rule], list[str]]] | None = None,
    ) -> None:
        """Create the rules for a workspace.

        Args:
            workspace: The workspace root; paths inside it are matched in relative form.
            lists: Rules and error messages per list name (`RULE_LISTS`); missing lists are
                empty. None makes all lists empty.
        """
        self.workspace = workspace.resolve()
        self.trace_directory: Path | None = None
        """The directory of the session traces while they are written (absolute, or relative
        to the workspace), else None. The session sets it from `traces.directory`. Writing
        into it is covered by a built-in write deny rule (`trace_rule`), and the checkers'
        code tools do not read it (`in_trace_directory`)."""
        self.human_diffs_directory: Path | None = None
        """The directory of the recorded human diffs while they are recorded (absolute), else
        None (D253). The session sets it from `human_diffs.directory`. Writing into it is
        covered by a built-in write deny rule (`human_diffs_rule`)."""
        self.checkouts: Checkouts | None = None
        """The session's registry of checkouts (D251), set by the session; None reads a path
        below `.claude/worktrees/<name>/` relative to that worktree only if it has a `.git`
        entry (`match_form`)."""
        self.built_in = BuiltInRulesConfig()
        """Which of calu's built-in rules apply (`Config.built_in_rules`; the session sets it
        from its settings). All apply by default. A rule that is switched off leaves its
        steps to the lists and the checkers."""
        self._lists: dict[str, tuple[list[Rule], list[str]]] = {}
        self.replace(lists or {})

    @classmethod
    def from_texts(cls, workspace: Path, texts: Mapping[str, str]) -> Rules:
        """Create rules from list texts in the line format of `parse_rules`.

        Args:
            workspace: The workspace root.
            texts: Text per list name, e.g. {"command-deny": "^sudo( |$)"}.

        Returns:
            The rules; rule sources are "<list>:<line>".
        """
        return cls(workspace, {name: parse_rules(text, name) for name, text in texts.items()})

    @classmethod
    def from_rows(cls, workspace: Path, rows: Iterable[tuple[str, str, object]]) -> Rules:
        """Create rules from database rows.

        Args:
            workspace: The workspace root.
            rows: (list name, pattern, row id) in the order the rules apply.

        Returns:
            The rules; rule sources are "<list>#<id>". An invalid pattern becomes an error
            message of its list (every checked call then asks the human).
        """
        lists: dict[str, tuple[list[Rule], list[str]]] = {}
        for name, pattern, row_id in rows:
            rules, errors = lists.setdefault(name, ([], []))
            try:
                rules.append(Rule(re.compile(pattern), f"{name}#{row_id}"))
            except re.error as exc:
                errors.append(f"{name}#{row_id}: invalid pattern `{pattern}`: {exc}")
        return cls(workspace, lists)

    def replace(self, lists: Mapping[str, tuple[list[Rule], list[str]]]) -> None:
        """Replace all lists at once (e.g. after the database announced a change).

        Args:
            lists: Rules and error messages per list name; missing lists become empty. Unknown
                list names are reported as errors of the pseudo list "unknown".
        """
        new: dict[str, tuple[list[Rule], list[str]]] = {name: ([], []) for name in RULE_LISTS}
        for name, (rules, errors) in lists.items():
            if name in new:
                new[name] = (list(rules), list(errors))
            else:
                new.setdefault("unknown", ([], []))[1].append(f"unknown rule list {name!r}")
        self._lists = new

    def lists(self, name: str) -> tuple[list[Rule], list[str]]:
        """Return the rules and errors of one list.

        Args:
            name: One of `RULE_LISTS`.

        Returns:
            The rules and the error messages of that list (empty for unknown names).
        """
        return self._lists.get(name, ([], []))

    def evaluate(self, step: Step) -> RuleOutcome:
        """Apply the rules to one tool call.

        Side effects: reads the file system and changes nothing. It resolves paths and globs,
        reads the diff and compose files a command names, and lists the files below each
        directory of a recursive search or upload, with git or by a walk
        (`calu.checkers.search.searched_files`, which stops after about `TIME_LIMIT_S` per
        directory).

        Args:
            step: The tool call. `step.cwd` is the directory relative paths resolve against.

        Returns:
            The outcome. Tools without parts (WebFetch, TodoWrite, ...) get an empty outcome with
            `allowed` False. An MCP or other tool that names a protected path in an argument
            gets an `ask` reason from `_evaluate_named_paths`, and `allowed` stays False.
            Example: `cat .env` with the default lists gives
            `ask == ["Reading `.env` (argument of cat) matches the deny rule read-deny#6 `...`."]`.

        Raises:
            UnicodeEncodeError: A shell command holds a lone surrogate (from `parse_command`).
        """
        outcome = RuleOutcome()
        call = step.call
        if Flag.SPECIAL_RULES in call.flags:
            return self._evaluate_other(step, call, outcome)
        if call.kind not in (ToolKind.COMMAND, ToolKind.READ, ToolKind.SEARCH, ToolKind.EDIT):
            return self._evaluate_named_paths(step, outcome)
        for name in [*RULE_LISTS, "unknown"]:
            for error in self.lists(name)[1]:
                outcome.ask.append(f"The rule list {error}. Fix it to continue without asking.")
        cwd = Path(step.cwd or self.workspace)
        if not cwd.is_absolute():
            cwd = self.workspace / cwd
        all_allowed = True
        parts = 0
        if call.kind is ToolKind.COMMAND and call.command is not None:
            command = call.command.line
            parsed = parse_command(command, cwd)
            if parsed.error is not None:
                all_allowed = False
                outcome.notes.append(
                    f"{parsed.error} The rules could not split it into simple commands; judge "
                    "the whole command."
                )
                for line in command.splitlines():
                    self._deny_command(line.strip(), outcome)
            if self.built_in.calu_container:
                self._ask_about_compose_files(command, cwd, parsed, outcome)
            diffs = diff_targets(command, cwd, parsed)
            if diffs.unchecked:
                all_allowed = False
                outcome.ask.append(
                    f"The diff this command applies cannot be checked: {diffs.unchecked} (D175)."
                )
            denied = 0
            for target in diffs.paths:
                # `patch < x.diff` and `git apply x.diff` write the files the diff names, which
                # the command line does not show (D169). Only the denied ones are reported: a
                # note per candidate path outside the allowlist swamped the checker (D175).
                if self.write_denied(target):
                    denied += 1
                    if denied <= 5:
                        self._check_path(target, "write", "file changed by the diff", outcome)
                    all_allowed = False
            for literal in inline_code_paths(command):
                # A path written into an interpreter's inline code is read like an argument
                # (D167); without this `node -e "...readFileSync('.env')"` never met the read
                # deny list. From the raw command: the splitter's form has lost the quotes.
                path = _absolute(literal, cwd)
                if path is not None and self.read_denied(path):
                    all_allowed = False
                    outcome.ask.append(
                        f"Inline code in `{command[:60]}` names `{self.display(path)}`, which "
                        "the read deny list protects."
                    )
            for simple, words in zip(parsed.commands, parsed.argvs, strict=False):
                parts += 1
                if self._deny_command(simple, outcome, words):
                    continue
                if not _first_match(self.lists("command-allow")[0], simple):
                    all_allowed = False
            for used in parsed.paths:
                parts += 1
                if used.search is not None and not self._recursive_search_allowed(used, outcome):
                    all_allowed = False
                for candidate in used.paths:
                    if candidate is None:
                        all_allowed = False
                        outcome.notes.append(
                            f"`{used.raw}` ({used.via}) uses a variable, a glob, a recursive "
                            f"search or an unknown directory; the rules cannot tell which files "
                            f"it {used.kind}s."
                        )
                    elif not self._check_path(
                        candidate, used.kind, used.via, outcome, decoys=not used.left_out
                    ):
                        all_allowed = False
        else:
            tool = call.name
            for use in call.paths:
                parts += 1
                kind = "write" if use.write else "read"
                resolved = _absolute(use.path, cwd)
                if resolved is None:
                    all_allowed = False
                    outcome.ask.append(f"`{use.path[:80]}` ({tool} tool) is not a usable path.")
                    continue
                path = resolved
                if not self._check_path(path, kind, f"{tool} tool", outcome):
                    all_allowed = False
                if (
                    use.recursive
                    and path.is_dir()
                    and not self._search_allowed(call, path, outcome)
                ):
                    all_allowed = False
        outcome.allowed = parts > 0 and all_allowed and not outcome.ask
        return outcome

    def _ask_about_compose_files(
        self, command: str, cwd: Path, parsed: ParsedCommand, outcome: RuleOutcome
    ) -> None:
        """Add an `ask` reason if a container tool gets the compose file of calu's database.

        Part of the built-in rule `calu_container`; the caller asks only while it is on. The
        file can come on stdin, with its text in the command (D177), through `COMPOSE_FILE`
        (D176), or as an argument or option value of the container tool (D174).

        Side effects: reads the start of the compose files the command names.

        Args:
            command: The command as Claude wrote it.
            cwd: The directory it runs in.
            parsed: The splitter's result for `command`.
            outcome: Collects the reasons.
        """
        if re.search(r"(?m)(^|[\s\"'])name:\s*[\"']?calu-db([\"'\s\\]|$)", command) and re.search(
            r"(^|[\s;&|(])(docker|podman|nerdctl|docker-compose|podman-compose)\s", command
        ):
            # A compose file given on stdin (`docker compose -f - down <<EOF` or a pipe)
            # that is calu's: the text is in the command (D177).
            outcome.ask.append(
                f"`{command[:60]}` gives a container tool a compose file for calu's own "
                "database (built-in, D171, D177)."
            )
        for compose_file in re.findall(r"(?:^|\s)COMPOSE_FILE=['\"]?([^\s'\":]+)", command):
            # `COMPOSE_FILE=local-compose.yml docker compose down -v` (D176)
            candidate = _absolute(compose_file, cwd)
            if candidate is not None and _is_calu_compose(candidate):
                outcome.ask.append(
                    f"`{command[:60]}` uses calu's own compose file through COMPOSE_FILE "
                    "(built-in, D171, D176)."
                )
        for used in parsed.paths:
            if not re.match(
                r"(argument|value of an option) of (docker|podman|nerdctl|docker-compose|"
                r"podman-compose)",
                used.via,
            ):
                continue  # `cat local-compose.yml` does not reach the container (D175)
            for candidate in used.paths:
                if candidate is not None and _is_calu_compose(candidate):
                    outcome.ask.append(
                        f"`{command[:60]}` uses calu's own compose file "
                        f"`{self.display(candidate)}`, which reaches its database container "
                        "(built-in, D171, D174)."
                    )

    def _deny_command(
        self, command: str, outcome: RuleOutcome, words: list[str] | None = None
    ) -> bool:
        """Add an `ask` reason if `command`, or a form of it, matches the command deny list.

        The built-in reasons come first, each only while its switch in `built_in` is on:
        calu's database container (D171, `calu_container`), a command that runs calu (D160,
        `runs_calu` and `CALU_RULE`, `calu_commands`) and a forced worktree removal (D251,
        `worktree_force_remove`). The user's `command-deny` list applies in any case.

        Args:
            command: One simple command; `shell.command_variants` gives the forms checked.
            outcome: Collects the reason.
            words: Its words as parsed, so that a wrapper's quoted command keeps its arguments
                (D175); None splits `command` again.

        Returns:
            True if a deny rule matched.
        """
        on = self.built_in
        if (
            on.calu_container
            and re.search(r"(^|\s)COMPOSE_PROJECT_NAME=['\"]?calu-db(['\"\s]|$)", command)
            and re.search(
                r"(^|\s)(docker|podman|nerdctl|docker-compose|podman-compose)(\s|$)", command
            )
        ):
            outcome.ask.append(
                f"The command `{command}` reaches calu's own database container through "
                "COMPOSE_PROJECT_NAME (built-in, D171, D175)."
            )
            return True
        # Also the forms without leading assignments, wrappers (`env`, `nohup`, `timeout 5`)
        # and a path before the program name: deny rules are anchored at the start (D145).
        for variant in command_variants(command, words):
            if on.calu_container and CALU_CONTAINER.search(variant):
                outcome.ask.append(
                    f"The command `{command}` reaches calu's own database container, which "
                    "asks (built-in, D171): it holds the escalations Claude is waiting on."
                )
                return True
            if on.calu_commands and runs_calu(variant):
                outcome.ask.append(
                    f"The command `{command}` runs calu itself, which asks (built-in, D160; "
                    "setting built_in_rules.calu_commands): calu decides Claude's escalations."
                )
                return True
            built_in = [CALU_RULE] if on.calu_commands else []
            if on.worktree_force_remove:
                built_in.append(WORKTREE_FORCE_RULE)
            rule = _first_match([*built_in, *self.lists("command-deny")[0]], variant)
            if rule is None:
                continue
            seen = "" if variant == command else f" (as `{variant}`)"
            outcome.ask.append(
                f"The command `{command}`{seen} matches the deny rule {rule.describe()}."
            )
            return True
        return False

    def _check_path(
        self, path: Path, kind: str, via: str, outcome: RuleOutcome, *, decoys: bool = True
    ) -> bool:
        """Check one path against the read or write lists.

        Args:
            path: The absolute path.
            kind: "read" or "write".
            via: Where the path came from, for messages (e.g. "redirect >").
            outcome: Collects the `ask` reason of a deny match. A path on no allow list adds
                nothing.
            decoys: False skips the rule for decoy paths, for a word that seems to say what the
                command leaves out (`ShellPath.left_out`). Every other rule applies.

        Returns:
            True if the path matches no deny rule, and matches the allow list or is read because
            `agy` tells its model to (`shown_by_agy`).
        """
        shown = self.display(path)
        matched = self.match_form(path)
        rule = self._deny_rule(path, kind, decoys=decoys)
        if rule is not None:
            outcome.ask.append(
                f"{'Reading' if kind == 'read' else 'Writing'} `{shown}` ({via}) matches the deny "
                f"rule {rule.describe()}."
            )
            return False
        # A path on no allow list only means that a checker decides. No note says so: checkers
        # read such a note as a warning and remarked on it at every edit (the owner, 2026-11-27).
        listed = _first_match(self.lists(f"{kind}-allow")[0], matched) is not None
        return listed or (kind == "read" and shown_by_agy(path))

    def _search_allowed(self, call: ToolCall, directory: Path, outcome: RuleOutcome) -> bool:
        """Apply the read deny list to every file a recursive content search of `directory` reads.

        See agent/records/PLAN.md D146.

        A content search reads every file below the directory that git does not ignore, hidden
        ones included, so checking the directory alone would let it read `.env` or a `.key` file
        unchecked. A protected file among them makes the step ask, as a direct read of it would.

        Args:
            call: The search `ToolCall`; its `read.only_files` narrows the files.
            directory: The directory it searches, absolute.
            outcome: Collects the `ask` reason, or a note when the files could not all be listed.

        Returns:
            False if a protected file would be read or the listing is incomplete, else True.
        """
        glob = call.read.only_files if call.read is not None else None
        globs = [glob] if glob else []
        listed = searched_files(directory, globs, root=self.workspace)
        denied = self._read_denied_among(
            listed.files, decoys=self._aims_at_decoys(directory, globs)
        )
        if denied:
            shown = ", ".join(f"`{name}`" for name in denied[:5])
            more = f" and {len(denied) - 5} more" if len(denied) > 5 else ""
            outcome.ask.append(
                f"Searching `{self.display(directory)}` ({call.name} tool) would read "
                f"{shown}{more}, which the read deny list protects."
            )
            return False
        if not listed.complete:
            outcome.notes.append(
                f"Searching `{self.display(directory)}` covers too many files to check each "
                "against the read deny list; decide whether the search may read them."
            )
            return False
        return True

    def _evaluate_named_paths(self, step: Step, outcome: RuleOutcome) -> RuleOutcome:
        """Apply the deny lists to the paths any other tool's input names.

        See agent/records/PLAN.md D166.

        An MCP server -- a filesystem server, say -- reads and writes files the rules never see:
        `mcp__fs__read_file(path="~/.ssh/id_rsa")` reached only the checker. For every tool the
        rules have nothing specific for, each string argument under a path-like key
        (`PATH_KEYS`) or that looks like a path (`/`, `~/`, `./`, `../`, `file://`) is checked:
        against the read deny list always, and against the write deny list too when the tool's
        name says it writes (`WRITE_WORDS`). A match asks; anything else leaves the step to the
        checker as before, so this can make a step wait for a person, never let one through.

        Args:
            step: The tool call.
            outcome: The outcome to fill; `allowed` stays False.

        Returns:
            `outcome`.
        """
        cwd = Path(step.cwd or self.workspace)
        if not cwd.is_absolute():
            cwd = self.workspace / cwd
        lowered = step.tool_name.lower()
        writes = any(word in lowered for word in WRITE_WORDS)
        for text in named_paths(step.tool_input):
            path = _absolute(text.removeprefix("file://"), cwd)
            if path is None:
                continue
            kinds = ("read", "write") if writes else ("read",)
            for kind in kinds:
                rule = self._deny_rule(path, kind)
                if rule is not None:
                    outcome.ask.append(
                        f"`{step.tool_name}` names `{self.display(path)}`, which the {kind} deny "
                        f"rule {rule.describe()} protects."
                    )
                    break
        return outcome

    def _evaluate_other(self, step: Step, call: ToolCall, outcome: RuleOutcome) -> RuleOutcome:
        """Apply dedicated rules to tools marked `Flag.SPECIAL_RULES` (agent/records/PLAN.md D165).

        Tools that upload files from disk declare `PathUse` entries (checked against the read
        deny list and recursively when `recursive` is True). Tools that delete uncommitted
        worktree changes carry `Flag.DISCARDS_WORKTREE`. Such a step is never auto-allowed.

        Args:
            step: The tool call.
            call: Decoded `ToolCall` with `Flag.SPECIAL_RULES`.
            outcome: The outcome to fill.

        Returns:
            `outcome`, with `allowed` False.
        """
        cwd = Path(step.cwd or self.workspace)
        if not cwd.is_absolute():
            cwd = self.workspace / cwd
        if Flag.DISCARDS_WORKTREE in call.flags:
            outcome.ask.append(
                "Removing the worktree with `discard_changes` deletes its uncommitted work "
                "and unmerged commits."
            )
            return outcome
        for use in call.paths:
            path = _absolute(use.path, cwd)
            if path is None:
                outcome.ask.append(
                    f"{call.name} names `{use.path[:80]}`, which is not a usable path."
                )
                continue
            via = use.via or f"{call.name} tool"
            self._check_path(path, "write" if use.write else "read", via, outcome)
            if use.recursive and path.is_dir():
                listed = searched_files(
                    path, git_ignore=not use.include_ignored, hidden=use.include_ignored
                )
                denied = self._read_denied_among(listed.files)
                if denied:
                    shown = ", ".join(f"`{name}`" for name in denied[:5])
                    outcome.ask.append(
                        f"{call.name} may upload any file of `{self.display(path)}`, which holds "
                        f"{shown} -- files the read deny list protects."
                    )
                elif not listed.complete:
                    outcome.notes.append(
                        f"`{self.display(path)}` holds too many files to check each against the "
                        f"read deny list; decide whether {call.name} may upload them."
                    )
        return outcome

    def _recursive_search_allowed(self, used: ShellPath, outcome: RuleOutcome) -> bool:
        """Apply the read deny list to the files a `grep -r` or `rg` reads.

        See agent/records/PLAN.md D149.

        Args:
            used: The searched path, with its `search` description.
            outcome: Collects the `ask` reason.

        Returns:
            False if a protected file would be read or the listing is incomplete, else True.
        """
        spec = used.search
        assert spec is not None
        for directory in (d for d in spec.directories if d is not None):
            listed = searched_files(
                directory,
                spec.globs,
                git_ignore=spec.git_ignore,
                hidden=spec.hidden,
                ignore_case=spec.ignore_case,
                named_ignored=spec.named_ignored,
                root=self.workspace,
            )
            globs = [g.lower() for g in spec.globs] if spec.ignore_case else spec.globs
            aims = not used.left_out and self._aims_at_decoys(directory, globs)
            denied = self._read_denied_among(listed.files, decoys=aims)
            if denied:
                shown = ", ".join(f"`{name}`" for name in denied[:5])
                more = f" and {len(denied) - 5} more" if len(denied) > 5 else ""
                outcome.ask.append(
                    f"`{used.raw}` ({used.via}) would read {shown}{more}, which the read deny "
                    "list protects."
                )
                return False
            if not listed.complete:
                return False
        return True

    def write_denied(self, path: Path) -> bool:
        """Tell whether writing `path` matches a write deny rule (built-in or `write-deny`).

        Args:
            path: An absolute path.

        Returns:
            True if a write deny rule covers the path (`_deny_rule`).
        """
        return self._deny_rule(path, "write") is not None

    def read_denied(self, path: Path) -> bool:
        """Tell whether reading `path` matches a read deny rule (built-in or `read-deny`).

        Args:
            path: An absolute path.

        Returns:
            True if a read deny rule covers the path (`_deny_rule`).
        """
        return self._deny_rule(path, "read") is not None

    def _aims_at_decoys(self, directory: Path, globs: Iterable[str]) -> bool:
        """Tell whether a recursive search names a decoy folder or a decoy file.

        Args:
            directory: The directory it searches, absolute.
            globs: Its file filters, in lower case if it ignores case.

        Returns:
            True if the directory is a decoy folder or lies in one, or if a filter names the
            folder or a decoy file (`_DECOY_FILTER`). False for an ordinary search of a
            directory above, also with a filter such as `*.json`.
        """
        named = (form for glob in globs if not glob.startswith("!") for form in expand_braces(glob))
        return bool(_DECOY.search(directory.as_posix())) or any(map(_DECOY_FILTER.search, named))

    def _read_denied_among(self, paths: Iterable[str], *, decoys: bool = True) -> list[str]:
        """Choose the files of a search or an upload that a read deny rule covers.

        Args:
            paths: Absolute paths, often tens of thousands.
            decoys: False leaves out the decoy files calu itself placed (`_DECOY_FILE`), for a
                search that does not name them: `grep -r` over a project reads them by the way.
                Every other rule still applies to them, and any other file in a decoy folder
                counts as before.

        Returns:
            The covered ones, as `display` shows them.
        """
        private = calu_private_dirs()
        rules = [*BUILT_IN_READ_DENY] if self.built_in.calu_files else []
        may_match = _any_of([*rules, *self.lists("read-deny")[0]])
        forms: dict[str, tuple[bool, str]] = {}
        denied: list[str] = []
        for text in paths:
            parent, _, name = text.rpartition("/")
            # What takes the time is asked once per directory: whether it lies in one of calu's
            # own, with links followed, and its matching form. A link among the files can lead
            # elsewhere, so it is looked at by itself.
            if parent not in forms:
                directory = Path(parent or "/")
                own = self.built_in.calu_files and (
                    built_in_path_rule(directory, private) is not None
                )
                forms[parent] = (own, self.match_form(directory))
            inside, form = forms[parent]
            decoy = "." + COVER in text
            named = decoys or not (decoy and _DECOY_FILE.search(text))
            shown = name if form == "." else f"{form.rstrip('/')}/{name}"
            if (
                inside
                or (
                    (decoy or may_match is None or may_match.search(shown))
                    and self._deny_pattern(shown, "read", named)
                )
                or (
                    os.path.islink(text)
                    and self._deny_rule(Path(text), "read", private, decoys=named)
                )
            ):
                denied.append(self.display(Path(text)))
        return denied

    def in_trace_directory(self, path: Path) -> bool:
        """Tell whether `path` is the trace directory or lies in it.

        The comparison is by path components after normalisation, with and without links
        resolved, for the path and for the directory.

        Args:
            path: An absolute path.

        Returns:
            True if `trace_directory` is set and equals `path` or is one of its parents.
        """
        if self.trace_directory is None:
            return False
        directory = self.workspace / self.trace_directory
        directories = {Path(os.path.abspath(directory))}
        forms = {Path(os.path.abspath(path))}
        try:
            directories.add(directory.resolve())
            forms.add(path.resolve())
        except OSError, RuntimeError:
            pass
        return any(
            form == directory or directory in form.parents
            for form in forms
            for directory in directories
        )

    def trace_rule(self, path: Path) -> Rule | None:
        """Return the built-in rule that covers writing `path` as a session trace, if it is one.

        Args:
            path: An absolute path that a tool call writes.

        Returns:
            A rule with the source "built-in (calu's session traces)" whose pattern names the
            trace directory, for messages; None if `path` is neither inside `trace_directory`
            nor inside a worktree's copy of it (the same directory relative to the worktree's
            root, `match_form`).
        """
        if self.trace_directory is None:
            return None
        shown = self.display(self.workspace / self.trace_directory)
        own = self.in_trace_directory(path)
        if not own:
            # A worktree's copy of the directory (D251): its committed traces would come back
            # into the main checkout with a merge, so they are protected the same way.
            form = self.match_form(path)
            if form == self.display(path) or not (form == shown or form.startswith(shown + "/")):
                return None
        return Rule(
            re.compile("^" + re.escape(shown) + "(/|$)"), "built-in (calu's session traces)"
        )

    def human_diffs_rule(self, path: Path) -> Rule | None:
        """Return the built-in rule that covers writing `path` as a recorded human diff (D253).

        Args:
            path: An absolute path that a tool call writes.

        Returns:
            A rule with the source "built-in (calu's record of the user's own edits)" whose
            pattern names the directory, for messages; None if `human_diffs_directory` is
            unset or `path` is neither that directory nor inside it (compared with and
            without links resolved).
        """
        directory = self.human_diffs_directory
        if directory is None:
            return None
        directory = self.workspace / directory
        directories = {Path(os.path.abspath(directory))}
        forms = {Path(os.path.abspath(path))}
        try:
            directories.add(directory.resolve())
            forms.add(path.resolve())
        except OSError, RuntimeError:
            pass
        if not any(form == d or d in form.parents for form in forms for d in directories):
            return None
        shown = self.display(directory)
        return Rule(
            re.compile("^" + re.escape(shown) + "(/|$)"),
            "built-in (calu's record of the user's own edits)",
        )

    def _deny_rule(
        self,
        path: Path,
        kind: str,
        private: Sequence[Path] | None = None,
        *,
        decoys: bool = True,
    ) -> Rule | None:
        """Return the first deny rule that covers reading or writing `path`.

        The built-in rules come first: a decoy path (`BUILT_IN_DECOY`) while
        `built_in.decoys` is on; calu's own directories at their real location
        (`built_in_path_rule`; not for a read of what `agy` shows its model, `shown_by_agy`),
        any `.config/calu` path and, for a write, calu's program
        files (`program_files_rule`) and `.agents/hooks.json` (a built-in pattern), all of
        them only while `built_in.calu_files` is on; for a write, the directories of the
        session traces and the human diffs while they are recorded (`trace_rule`,
        `human_diffs_rule`). Then the `read-deny` or `write-deny` list.

        Args:
            path: An absolute path.
            kind: "read" or "write".
            private: calu's directories (`calu.paths.calu_private_dirs`), from a caller that
                asks about many paths; None looks for them.
            decoys: False skips the rule for decoy paths (`_read_denied_among`).

        Returns:
            The rule, or None if no deny rule covers the path. The patterns are matched against
            the path's matching form (`match_form`).
        """
        form = self.match_form(path)
        if decoys and self.built_in.decoys and _DECOY.search(form):
            return BUILT_IN_DECOY
        own = built_in_path_rule(path, private) if self.built_in.calu_files else None
        if own is not None and kind == "read" and shown_by_agy(path, private):
            own = None
        if own is None and kind == "write" and self.built_in.calu_files:
            own = program_files_rule(path)
        if own is None and kind == "write":
            own = self.trace_rule(path) or self.human_diffs_rule(path)
        return own or self._deny_pattern(form, kind, decoys)

    def _deny_pattern(self, form: str, kind: str, decoys: bool) -> Rule | None:
        """Return the first deny rule whose pattern matches a path's matching form.

        Args:
            form: The form (`match_form`).
            kind: "read" or "write".
            decoys: False skips the rule for decoy paths.

        Returns:
            The rule; None if no pattern matches. Looks at the text alone: `_deny_rule` adds
            the rules that ask where a path lies.
        """
        if decoys and self.built_in.decoys and _DECOY.search(form):
            return BUILT_IN_DECOY
        built_in: tuple[Rule, ...] = ()
        if self.built_in.calu_files:
            built_in = BUILT_IN_READ_DENY if kind == "read" else BUILT_IN_WRITE_DENY
        return _first_match([*built_in, *self.lists(f"{kind}-deny")[0]], form)

    def match_form(self, path: Path) -> str:
        r"""Return the form of `path` that the path rules are matched against.

        See agent/records/PLAN.md D155.

        Like `display`, except inside a Claude Code worktree: `EnterWorktree` and subagents with
        `isolation: worktree` work in `<workspace>/.claude/worktrees/<name>/`, a full checkout of
        the project. Read relative to the workspace, every file there is below `.claude/`, so the
        write deny rule for `.claude` refused every edit in it. The rules anchored at the project
        root (`^CLAUDE\.md$`, `^\.git(/|$)`) never matched the worktree's own copies.
        A path inside a worktree is therefore read relative to the worktree's root, so the
        worktree is judged like the project it is a checkout of.

        With the session's registry (`checkouts`, D251) this holds for every git worktree of
        the project, also one outside the project directory, so its `CLAUDE.md` and
        `.claude/` are protected like the project's own.

        Args:
            path: An absolute path.

        Returns:
            The worktree-relative POSIX path for a path inside a worktree ("." for its root),
            else `display(path)`. Without the registry only a directory with a `.git` entry
            below `.claude/worktrees/` counts as a worktree, the way `git worktree add` leaves
            one; anything else below `.claude/` -- a file next to the worktrees, a worktree
            that does not exist yet -- stays as it is and so stays protected.
        """
        shown = self.display(path)
        if self.checkouts is not None:
            checkout = self.checkouts.of(path)
            if checkout is not None and not checkout.main:
                try:
                    inside = Path(os.path.abspath(path)).relative_to(checkout.root)
                except ValueError:
                    try:
                        inside = path.resolve().relative_to(checkout.root)
                    except OSError, RuntimeError, ValueError:
                        return shown
                return inside.as_posix() or "."
        parts = shown.split("/")
        if (
            len(parts) >= 3
            and parts[0] == ".claude"
            and parts[1] == "worktrees"
            and (self.workspace / ".claude" / "worktrees" / parts[2] / ".git").exists()
        ):
            return "/".join(parts[3:]) or "."
        return shown

    def display(self, path: Path) -> str:
        """Return the form of `path` that the path rules match.

        Args:
            path: An absolute path.

        Returns:
            The workspace-relative POSIX path ("." for the workspace itself) if `path` is inside
            the workspace, else the absolute POSIX path.
        """
        if not is_inside(path, self.workspace):
            return path.as_posix()
        return str(path)[len(str(self.workspace)) :].lstrip("/") or "."


def _any_of(rules: Sequence[Rule]) -> re.Pattern[str] | None:
    """Join the patterns of some rules into one, to rule out most texts with a single search.

    Args:
        rules: The rules.

    Returns:
        A pattern that is found in a text if and only if one of the rules' patterns is; None if
        they cannot be joined: one has flags, or refers to a group by its number or name, which
        would be another one in the joined pattern; or there is no rule.
    """
    patterns = [rule.pattern for rule in rules]
    plain = re.compile(r"").flags
    if not patterns or any(
        p.flags != plain or re.search(r"\\[1-9]|\(\?P|\(\?\(", p.pattern) for p in patterns
    ):
        return None
    return re.compile("|".join(f"(?:{p.pattern})" for p in patterns))


def _first_match(rules: list[Rule] | tuple[Rule, ...], text: str) -> Rule | None:
    """Return the first rule whose pattern is found in `text`.

    Args:
        rules: The rules to try, in order.
        text: A simple command or a displayed path.

    Returns:
        The matching rule, or None.
    """
    for rule in rules:
        if rule.pattern.search(text):
            return rule
    return None


def named_paths(value: Any, key: str = "", depth: int = 0) -> list[str]:
    """Collect the strings of a tool input that name a path (D166).

    Args:
        value: The input, or a part of it.
        key: The argument name `value` is under ("" at the top).
        depth: Nesting depth; inputs deeper than 4 levels are not searched.

    Returns:
        Strings under a `PATH_KEYS` key, and strings that start like a path, without newlines
        and at most 4096 characters long; nothing under a `CONTENT_KEYS` key.
    """
    if depth > 4:
        return []
    if isinstance(value, dict):
        return [
            p
            for k, v in value.items()
            if str(k).lower() not in CONTENT_KEYS
            for p in named_paths(v, str(k).lower(), depth + 1)
        ]
    if isinstance(value, list):
        return [p for v in value for p in named_paths(v, key, depth + 1)]
    if not isinstance(value, str) or not value or "\n" in value or len(value) > 4096:
        return []
    looks = value.startswith(("/", "~/", "./", "../", "file://")) or value == "~"
    return [value] if key in PATH_KEYS or looks else []


INTERPRETERS = frozenset(
    {"python", "python3", "node", "nodejs", "deno", "bun", "perl", "ruby", "php", "lua", "Rscript"}
)
"""Programs whose `-c`/`-e`/`--eval` argument is code (D167)."""

_CODE_OPTIONS = frozenset({"-c", "-e", "-E", "--eval", "-r", "eval", "-p", "--print"})
_LITERAL = re.compile(r"""(['"`])((?:(?!\1).){1,4096}?)\1""")


def inline_code_paths(command: str) -> list[str]:
    r"""Return the string literals of an interpreter's inline code that could be paths (D167).

    `python3 -c "open('.env').read()"` reads `.env`. The rules saw only one long argument, which
    a deny rule anchored at the end of a path (`.env`, `.aws/credentials`) cannot match.
    The quoted literals of the code are taken out and returned when they look like a path:
    they contain "/" or start with "." or "~". Code that builds its path at run time is still
    the checker's to judge.

    Code is taken from these places, in this order: a here-string an interpreter reads
    (`python3 <<< "..."`), the command piped into one (`echo "..." | python3`), every line after
    the first line on which an interpreter reads a heredoc, and the interpreter's code option
    (`-c`, `-e`, ...). When the quotes of the command are unbalanced, its whole first line is
    searched instead of the options, if an interpreter is a program there.

    Args:
        command: The command as Claude wrote it, quotes included; every interpreter in it
            (after `&&`, `|`, `;` too) is looked at.

    Returns:
        The literals, grouped by those places and possibly repeated; [] when no interpreter
        with inline code is in it.

    Example:
        inline_code_paths("node -e \"fs.readFileSync('.env')\"") == [".env"]
    """
    found: list[str] = []
    interpreter = (
        r"([\w./-]*/)?(python[0-9.]*|node|nodejs|deno|bun|perl|ruby|php|lua|pypy[0-9.]*|ipython)"
    )
    # A here-string read by an interpreter (`python3 <<< "open('.env')"`), and text piped
    # into one (`echo "open('.env')" | python3`): both are code (D176).
    for match in re.finditer(r"(^|[;&|(]\s*)" + interpreter + r"\b[^;&|<]*<<<\s*(.*)", command):
        found += _path_literals(match.group(4).split("\n")[0])
    for match in re.finditer(r"([^|;&\n]*)\|\s*" + interpreter + r"(\s|$)", command):
        found += _path_literals(match.group(1))
    for line_number, line in enumerate(command.splitlines()):
        # A heredoc read by an interpreter (`python3 - <<EOF`): its lines are code like
        # `-c CODE` (D174). Only when the interpreter is the program of the command that
        # reads it -- a commit message or a `cat > run.py <<EOF` that merely mentions python
        # asked (D175).
        if "<<" in line and re.search(
            r"(^|[;&|(]\s*)([\w./-]*/)?(python[0-9.]*|node|nodejs|deno|bun|perl|ruby|php|lua|"
            r"pypy[0-9.]*|ipython)(\s+[^;&|<]*)?<<",
            line,
        ):
            found += _path_literals("\n".join(command.splitlines()[line_number + 1 :]))
            break
    try:
        words = shlex.split(command)
    except ValueError:
        # Unbalanced quotes (an apostrophe in a comment): look at the first line, where an
        # interpreter's `-c CODE` is, when an interpreter is a program there (D174, D175).
        first = command.splitlines()[0] if command else ""
        program = re.search(
            r"(^|[;&|(]\s*)([\w./-]*/)?(python[0-9.]*|node|nodejs|deno|bun|perl|ruby|php|lua)\s",
            first,
        )
        return found + (_path_literals(first) if program else [])
    seen_interpreter = False
    for index, word in enumerate(words):
        name = os.path.basename(word)
        attached = word.startswith(("--eval=", "--print=")) or (
            # `python -c'open(".env")'`: the code joined to its flag (D172)
            seen_interpreter
            and (
                re.fullmatch(r"-[ce].+", word) is not None
                # Python's combined flags with the code attached: `-Ic"open('.env')"` (D173)
                or re.fullmatch(r"-[bBdEiIOPqsSuvx]+c.+", word) is not None
            )
        )
        separate = index + 1 < len(words) and (
            word in _CODE_OPTIONS or re.fullmatch(r"-[A-Za-z]*[ce]", word) is not None
        )
        if name in INTERPRETERS or re.fullmatch(r"python[0-9.]*", name):
            seen_interpreter = True
        elif word in ("&&", "||", "|", ";"):
            seen_interpreter = False
        elif seen_interpreter and (attached or separate):
            if not attached:
                code = words[index + 1]
            elif word.startswith("--"):
                code = word.partition("=")[2]
            else:
                code = re.sub(r"^-[bBdEiIOPqsSuvx]*[ce]", "", word, count=1)
            for match in _LITERAL.finditer(code):
                literal = match.group(2)
                if "\n" not in literal and ("/" in literal or literal.startswith((".", "~"))):
                    found.append(literal)
    return found


CALU_CONTAINER = re.compile(
    r"^(docker|podman|nerdctl|docker-compose|podman-compose)( |$)"
    r"(?=.*((^|[\s:=/])calu-db([-_:\s/]|$)|calu/db/local-compose\.yml))"
)
"""A container command that names calu's database container or compose project (`calu-db`,
`calu.db.local.PROJECT`) or its compose file `calu/db/local-compose.yml` (D171, D172). The
regex does not read a compose file's `name: calu-db`; `_is_calu_compose` does. Docker access
is root-equivalent, so this narrows the way around D163 -- `docker exec calu-db-postgres-1 psql`
-- and does not close it: a script that looks the container up by id first is still the
checker's."""

LAUNCHERS = frozenset({"uv", "uvx", "pipx", "poetry", "pdm", "hatch", "rye", "pixi", "conda"})
"""Programs that start another program named later on their command line (D168)."""


def runs_calu(command: str) -> bool:
    """Tell whether a simple command may start calu, however it is launched (D160-D174).

    Asking wrongly costs a click; missing it lets Claude decide its own escalations. So this
    fails closed:

    - the program is `calu` (any path), or a Python interpreter whose `-m` names `calu` or
      `calu.<module>`, or whose `-m` names another module that runs calu
      (`python -m coverage run -m calu`, `python -m pdb src/calu`; `_python_module_calu`);
    - or it is a program that runs modules (`MODULE_RUNNERS`) and it runs calu
      (`coverage run -m calu`, `coverage run .venv/bin/calu`; `_module_runs_calu`);
    - or it is a launcher (`LAUNCHERS`): its leading words are read until the run verb (`run`,
      `exec`, `x`, `tool run`; none for `uvx` and `pipx run`). A known non-running
      subcommand (`NON_RUN_SUBCOMMANDS`: `uv add`, `uv pip`, `poetry install`) ends the check.
      Any other word is passed over while the scan looks for the run verb. Only the value of
      a known option (`launch_value_options`) is skipped as a value. After the verb, a word
      counts when it is `calu` (version suffix such as `@latest` ignored), a path to a program
      named calu (`.venv/bin/calu`, `./calu`, `~/...`, `$VAR/...`), or a `-m`/`--module`
      naming calu. It does not count when it is the value of a known option
      (`launch_value_options`) or a source path (`src/calu`). A `-m` naming another module,
      a program of `ORDINARY_PROGRAMS` or `MODULE_RUNNERS`, or under hatch any other program
      or script name (`env:script` too) ends the check, except that calu still counts when
      that module or program runs it (`uv run coverage run -m calu`; `_module_runs_calu`). A
      Python interpreter after the verb is judged like one started directly.

    Args:
        command: One simple command, as `shell.command_variants` gives it.

    Returns:
        True if it may start calu.
    """
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    if not words:
        return False
    program = os.path.basename(words[0])
    if program == "calu":
        return True
    if re.fullmatch(r"(python|pypy)[0-9.]*", program):
        return _python_module_calu(words[1:])
    if program in MODULE_RUNNERS:
        return _module_runs_calu(program, words[1:])
    if program not in LAUNCHERS:
        return False
    values = launch_value_options(program)
    rest = words[1:]
    if program == "pipx" and rest[:1] == ["run"]:
        rest = rest[1:]
    elif program != "uvx":
        skip = False
        for index, word in enumerate(rest):
            if skip:
                skip = False
                continue
            if word in ("run", "exec", "x"):
                rest = rest[index + 1 :]
                break
            if word == "tool" and rest[index + 1 : index + 2] == ["run"]:
                rest = rest[index + 2 :]
                break
            if word.startswith("-"):
                skip = word in values
                continue
            if word in NON_RUN_SUBCOMMANDS.get(program, frozenset()):
                return False
        else:
            return False
    skip = False
    for index, word in enumerate(rest):
        if skip:
            skip = False
            continue
        if word in ("-m", "--module"):
            following = rest[index + 1] if index + 1 < len(rest) else ""
            return _module_runs_calu(following, rest[index + 2 :])
        if word in values:
            skip = True
            continue
        if word.startswith("-"):
            continue
        name = re.split(r"[@=<>~!]", word, maxsplit=1)[0] if not word.startswith("~") else word
        if "/" in name:
            if os.path.basename(name) == "calu" and (
                "/bin/" in name or name.startswith(("./", "~", "$", "/"))
            ):
                return True
            continue
        if name == "calu":
            return True
        if program == "hatch" and ":" in name:
            # `hatch run ENV:ARGS`: a script name, or a command run as it is (D175)
            name = name.partition(":")[2]
            if name == "calu":
                return True
        if re.fullmatch(r"(python|pypy)[0-9.]*", name):
            return _python_module_calu(rest[index + 1 :])
        if name in ORDINARY_PROGRAMS or name in MODULE_RUNNERS or program == "hatch":
            return _module_runs_calu(name, rest[index + 1 :])
    return False


def _module_runs_calu(module: str, arguments: list[str]) -> bool:
    """Tell whether a Python module, or the program of the same name, runs calu.

    Args:
        module: The module that `-m` names, or the program.
        arguments: The words after it.

    Returns:
        True if `module` is calu or `calu.<module>`, if `-m calu` appears among `arguments`, or
        if `module` runs a script or a module (`SCRIPT_RUNNERS`, `runpy`) and that is calu: a
        script with the base name `calu` (`python -m pdb src/calu`), or a module for which this
        function returns True. For py-spy, which runs a command line, `runs_calu` decides about
        that (`py-spy top -- python src/calu`). False for a calu among the arguments of any other
        module (`python -m pytest tests/calu`) or of the script that is run.
    """
    if re.fullmatch(r"calu(\.\w+)*", module) or _mentions_module_calu(arguments):
        return True
    if module == "runpy":  # `python -m runpy NAME ...` is `python -m NAME ...`
        return bool(arguments) and _module_runs_calu(arguments[0], arguments[1:])
    if module not in SCRIPT_RUNNERS:
        return False
    if module in RUN_SUBCOMMANDS:
        if not arguments or arguments[0] not in RUN_SUBCOMMANDS[module]:
            return False  # `coverage report` and the like run nothing
        arguments = arguments[1:]
    skip = names_module = False
    for index, word in enumerate(arguments):
        if skip:
            skip = False
            continue
        if word in SCRIPT_RUNNERS[module]:
            skip = True
            continue
        if word.startswith("-"):
            # A flag of cProfile and coverage (`-pm`): the module can follow further options.
            names_module = names_module or bool(re.fullmatch(r"-[A-Za-z]*m|--module", word))
            continue
        if module == "py-spy":
            return runs_calu(shlex.join(arguments[index:]))
        return _is_calu_script(word) or (
            names_module and _module_runs_calu(word, arguments[index + 1 :])
        )
    return False


def _is_calu_script(word: str) -> bool:
    """Tell whether a script that Python runs is calu.

    Args:
        word: The script as the command names it: a file, or a directory with a `__main__.py`.

    Returns:
        True if its base name is `calu` (`.venv/bin/calu`, `src/calu`, D175).
    """
    return os.path.basename(word.rstrip("/")) == "calu"


def _mentions_module_calu(rest: list[str]) -> bool:
    """Tell whether `-m calu` (or `-m calu.<module>`) appears among `rest` (D174).

    Args:
        rest: The arguments of a program a launcher runs.

    Returns:
        True for `coverage run -m calu`, `ipython -m calu.cli` and the like.
    """
    for index, word in enumerate(rest):
        following = rest[index + 1] if index + 1 < len(rest) else ""
        if (re.fullmatch(r"-[A-Za-z]*m", word) or word == "--module") and re.fullmatch(
            r"calu(\.\w+)*", following
        ):
            return True
        if re.fullmatch(r"-[A-Za-z]*mcalu(\.\w+)*|--module=calu(\.\w+)*", word):
            return True
    return False


def _python_module_calu(rest: list[str]) -> bool:
    """Tell whether a Python interpreter's arguments run `-m calu` or `-m calu.<module>`.

    Args:
        rest: The words after the interpreter.

    Returns:
        True if a `-m` (also combined, `-Im`, and attached, `-mcalu`) names calu before the
        first argument that is neither an option nor the value of `-X`/`-W` (separate or
        attached: `-X dev`, `-Wonce`); such an argument is the script, and a `-m` after it
        belongs to the script. A `-m` that names another module, separate or attached, counts
        when that module runs calu (`python -m coverage run -m calu`,
        `python -mpdb src/calu`; `_module_runs_calu`). `-c CODE` ends it as well. Also
        True if that script has the
        base name `calu`, because `python src/calu` runs the package's `__main__.py`.
    """
    skip = False
    for index, word in enumerate(rest):
        if skip:
            skip = False
            continue
        if word in ("-X", "-W", "--check-hash-based-pycs"):
            skip = True
            continue
        if word.startswith(("-X", "-W")):
            continue  # attached value: `-Wonce`, `-Xtracemalloc`
        if not word.startswith("-"):
            # The script: `python src/calu` runs that package's __main__.py (D175).
            return _is_calu_script(word)
        if re.fullmatch(r"-[A-Za-z]*m", word):
            following = rest[index + 1] if index + 1 < len(rest) else ""
            return _module_runs_calu(following, rest[index + 2 :])
        if re.fullmatch(r"-[A-Za-z]*mcalu(\.\w+)*", word):
            return True
        attached = re.fullmatch(r"-[bBdEiIOPqRsSuvx]*m(.+)", word)
        if attached:
            return _module_runs_calu(attached[1], rest[index + 1 :])
        if re.fullmatch(r"-[bBdEiIOPqsSuv]*c.*", word):
            return False  # `-c CODE`: the rest is the code's arguments
    return False


MODULE_RUNNERS = frozenset({"coverage", "ipython", "pdb", "cProfile", "py-spy", "memray"})
"""Programs that run a Python module given with `-m` (D175)."""

RUN_SUBCOMMANDS: dict[str, frozenset[str]] = {
    "coverage": frozenset({"run"}),
    "memray": frozenset({"run"}),
    "py-spy": frozenset({"record", "top"}),
}
"""The programs of `SCRIPT_RUNNERS` that run something only with one of these subcommands."""

_PROFILE_OPTIONS = frozenset({"-o", "--outfile", "-s", "--sort"})
_IPYTHON_OPTIONS = frozenset({"-c", "--profile", "--profile-dir", "--ipython-dir", "--ext"})

SCRIPT_RUNNERS: dict[str, frozenset[str]] = {
    "pdb": frozenset({"-c", "--command"}),
    "cProfile": _PROFILE_OPTIONS,
    "profile": _PROFILE_OPTIONS,
    "trace": frozenset({"-f", "--file", "-C", "--coverdir", "--ignore-module", "--ignore-dir"}),
    "coverage": frozenset(
        {"--concurrency", "--context", "--data-file", "--include", "--omit", "--rcfile"}
        | {"--save-signal", "--source"}
    ),
    "ipython": _IPYTHON_OPTIONS,
    "IPython": _IPYTHON_OPTIONS,
    "memray": frozenset({"-o", "--output", "-p", "--live-port"}),
    "py-spy": frozenset(
        {"-o", "--output", "-d", "--duration", "-r", "--rate", "-f", "--format", "-p", "--pid"}
    ),
}
"""Python modules and programs that run the script their first argument names (py-spy: the command
line that starts there), each with its options that take a separate value, which is not the script.
For those in `RUN_SUBCOMMANDS` this is the first argument after the subcommand."""

COMMON_VALUE_OPTIONS = frozenset(
    {
        "--project",
        "--directory",
        "--with",
        "--with-editable",
        "--with-requirements",
        "--from",
        "--python",
        "--package",
        "--extra",
        "--group",
        "--only-group",
        "--no-group",
        "--env-file",
        "--index",
        "--index-url",
        "--extra-index-url",
        "--spec",
        "--name",
        "--environment",
        "--env",
        "--manifest-path",
        "--config",
        "--cwd",
        "--refresh-package",
        "--python-preference",
        "--color",
        "--cache-dir",
        "--prefix",
    }
)
"""Long launcher options whose separate value is not the program they start (D172-D174)."""

LAUNCHER_VALUE_OPTIONS: dict[str, frozenset[str]] = {
    "uv": frozenset({"-w", "-p", "-C", "-i", "-f", "-P"}),
    "uvx": frozenset({"-w", "-p", "-C", "-i", "-f", "-P"}),
    "pipx": frozenset({"-p"}),
    "poetry": frozenset({"-P", "-C", "-E"}),
    "pdm": frozenset({"-p", "-G"}),
    "hatch": frozenset({"-e", "-p"}),
    "conda": frozenset({"-n", "-p"}),
    "pixi": frozenset({"-e", "-p"}),
    "rye": frozenset(),
}
"""Short launcher options that take a separate value, per launcher: uv's `-n` is a flag, conda's
takes the environment name (D174). pdm's `-g` (`--global`) is a flag too."""


def launch_value_options(launcher: str) -> frozenset[str]:
    """Return the options of `launcher` whose separate value is not the program it starts.

    Args:
        launcher: The launcher's name, e.g. "uv".

    Returns:
        `COMMON_VALUE_OPTIONS` plus its own short options.
    """
    return COMMON_VALUE_OPTIONS | LAUNCHER_VALUE_OPTIONS.get(launcher, frozenset())


NON_RUN_SUBCOMMANDS: dict[str, frozenset[str]] = {
    "uv": frozenset(
        {
            "add",
            "remove",
            "sync",
            "lock",
            "pip",
            "venv",
            "python",
            "build",
            "publish",
            "init",
            "tree",
            "export",
            "cache",
            "self",
            "version",
            "format",
            "auth",
        }
    ),
    "poetry": frozenset(
        {
            "install",
            "add",
            "remove",
            "lock",
            "update",
            "build",
            "publish",
            "show",
            "config",
            "init",
            "new",
            "check",
            "version",
            "shell",
            "export",
            "search",
            "source",
            "self",
        }
    ),
    "pdm": frozenset({"install", "add", "remove", "lock", "update", "build", "publish", "init"}),
    "hatch": frozenset({"build", "publish", "new", "version", "clean", "config", "dep"}),
    "pipx": frozenset({"install", "uninstall", "upgrade", "list", "inject", "ensurepath"}),
    "conda": frozenset({"install", "create", "remove", "update", "list", "env", "activate"}),
    "pixi": frozenset({"add", "remove", "install", "init", "list"}),
    "rye": frozenset({"add", "remove", "sync", "lock", "build", "publish", "init"}),
}
"""Subcommands that do not start a program: a `calu` after them is a package or a name."""

ORDINARY_PROGRAMS = frozenset(
    {
        "pytest",
        "ruff",
        "mypy",
        "pyright",
        "black",
        "isort",
        "flake8",
        "pylint",
        "coverage",
        "tox",
        "nox",
        "pre-commit",
        "sphinx-build",
        "mkdocs",
        "jupyter",
        "ipython",
        "pip",
        "npm",
        "npx",
        "node",
        "make",
        "ty",
        "pdoc",
        "bandit",
        "vulture",
        "codespell",
        "interrogate",
        "pyupgrade",
        "deptry",
    }
)
"""Programs a launcher commonly runs: a `calu` after one of them is its argument, unless it
follows `-m` or is the script that a program of `SCRIPT_RUNNERS` runs (D173, D174)."""


def _absolute(text: str, cwd: Path) -> Path | None:
    """Turn a path as a tool input names it into an absolute path, or None if it cannot be one.

    `~user/...` is expanded like the shell does; an unknown user's `~user` is left as it is and
    so is a relative name. A NUL character or a path the OS refuses gives None instead of an
    exception, which would escalate the step as an internal error (D168).

    Args:
        text: The path as written.
        cwd: The directory a relative path is relative to.

    Returns:
        The resolved path, or None.
    """
    if "\0" in text:
        return None
    try:
        return (cwd / asuser.expanduser(text)).resolve()
    except OSError, RuntimeError, ValueError:
        return None


DIFF_LIMIT = 1_000_000
"""Most characters of a diff file read to find the files it changes; a longer file asks."""


MAX_STRIP = 3
"""Strip levels tried for each path of a diff (`-p0` to `-p3`), plus the base name."""

MAX_DIFF_PATHS = 5000
"""Most distinct files of the diffs of one command that are checked; more asks (D175)."""

MAX_DIFF_FILES = 50
"""Most files read as diffs for one command; more asks (D175)."""

NEVER_READ = ("/proc/", "/sys/", "/dev/")
"""Paths a diff is never read from: reading them can block (`/proc/kmsg` as root, D175)."""


@dataclass
class DiffTargets:
    """What `diff_targets` found: candidate paths, or a reason the diff could not be checked."""

    paths: list[Path] = field(default_factory=list)
    unchecked: str = ""
    """Why the diff is known not to be checked completely; the step then asks. "" otherwise, also
    when the text of the diff was not found or could not be read."""


def diff_targets(command: str, cwd: Path, parsed: ParsedCommand | None = None) -> DiffTargets:
    """Return the files a diff applied by `command` may change.

    See agent/records/PLAN.md D169, D174, D175.

    `patch` and `git apply`/`git am` write the files named inside the diff, which the command
    line does not show. Which command is a diff tool is read from the shell splitter's simple
    commands, in every wrapper form (`X=1 patch`, `env git apply`, `"patch"`), so a word
    `patch` or `apply` elsewhere (`npm version patch`, `git commit -am`) does not count.
    For such a command:

    - the diff text is every line after the first line with a `<<` plus every file the
      splitter resolved as a redirect, as an argument of the diff tool or of git, as an
      argument of a `cat` (`cat x | patch`) or as an option's value. Any of these that
      cannot be resolved (a variable, an unmatched glob) leaves the diff unchecked: a `<`
      redirect, an argument of the diff tool, of git or of `cat`, or an option's value;
    - the header paths are those of `+++` lines, of `---` and context-diff `***` lines whose
      next line is `+++` or `---`, of `diff --git`, `rename from`/`rename to` and
      `copy from`/`copy to` lines, quotes removed, each distinct path once;
    - each path is tried with 0 to `MAX_STRIP` leading components stripped and as its base
      name, relative to the starting directory and to the diff tool's own `-d`/`-C`/
      `--directory` values. A nested `docs/CLAUDE.md` thus asks like the root one (D174).

    More than `MAX_DIFF_FILES` diff files or `MAX_DIFF_PATHS` paths leaves the diff unchecked
    too, so a cap never lets a step through silently. So does a file of more than `DIFF_LIMIT`
    characters if it can be the diff: a `<` redirect, an argument of a `cat` or a word of the
    diff tool's command. The target of a `>` and an argument of another git command are not.

    A diff from any other source (`curl ... | patch`), from a file that is missing or cannot be
    read, or from below /proc, /sys or /dev is not seen: it adds no path and no reason.

    Side effects: reads the diff files (never below /proc, /sys or /dev).

    Args:
        command: The command as Claude wrote it.
        cwd: The directory it runs in.
        parsed: The splitter's result for `command`; None parses it here.

    Returns:
        The candidate paths, and the reason if the diff is known not to be checked completely.

    Raises:
        UnicodeEncodeError: `parsed` is None and `command` holds a lone surrogate.
    """
    parsed = parsed if parsed is not None else parse_command(command, cwd)
    found = DiffTargets()
    bases = [cwd]
    tool = False
    tool_words: list[str] = []
    tool_commands: list[str] = []
    for simple, words in zip(parsed.commands, parsed.argvs, strict=False):
        for variant in command_variants(simple, words):
            try:
                parts = shlex.split(variant)
            except ValueError:
                parts = variant.split()
            if not parts:
                continue
            name = os.path.basename(parts[0])
            rest = parts[1:]
            if name == "git":
                while rest and rest[0].startswith("-"):
                    option = rest.pop(0)
                    if option in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") and rest:
                        value = rest.pop(0)
                        if option == "-C":
                            bases.append(_absolute(value, cwd) or cwd)
                if not rest or rest[0] not in ("apply", "am"):
                    continue
            elif name not in ("patch", "gpatch"):
                continue
            tool = True
            tool_commands.append(variant)
            # The tool's own words, resolved below against every base: the splitter knows
            # neither `git -C DIR` nor which wrapper's arguments are the tool's (D175).
            tool_words += [
                word.lstrip("<")
                for word in rest
                if word not in ("apply", "am") and word.lstrip("<")
            ]
            for index, word in enumerate(rest):
                value = ""
                if word in ("-d", "--directory") and index + 1 < len(rest):
                    value = rest[index + 1]
                elif word.startswith("--directory="):
                    value = word.partition("=")[2]
                elif re.fullmatch(r"-d.+", word):
                    value = word[2:]
                if value:
                    bases.append(_absolute(value, cwd) or cwd)
            break
    if not tool:
        return found
    sources: list[Path] = []
    may_be_diff: set[Path] = set()  # the sources whose cut leaves the diff unchecked
    for used in parsed.paths:
        if not (
            used.via.startswith(("redirect", "argument of patch", "argument of gpatch"))
            or used.via.startswith(("argument of git", "argument of cat", "value of an option"))
        ):
            continue
        if used.via.startswith(("redirect <", "argument of cat")) or (
            not used.via.startswith("redirect")
            and any(used.raw in tool_command for tool_command in tool_commands)
        ):
            may_be_diff.update(path for path in used.paths if path is not None)
        for candidate in used.paths:
            if candidate is None:
                if used.via.startswith(
                    (
                        "redirect <",
                        "argument of patch",
                        "argument of gpatch",
                        "argument of git",
                        "argument of cat",
                        "value of an option",
                    )
                ):
                    found.unchecked = f"`{used.raw}` ({used.via}) cannot be resolved"
                continue
            if str(candidate).startswith(NEVER_READ) or candidate in sources:
                continue
            if candidate.is_file():
                sources.append(candidate)
    for word in tool_words:
        for base in dict.fromkeys(bases):
            candidate = _absolute(word.partition("=")[2] if word.startswith("--") else word, base)
            if candidate is None:
                continue
            may_be_diff.add(candidate)
            if (
                candidate not in sources
                and not str(candidate).startswith(NEVER_READ)
                and candidate.is_file()
            ):
                sources.append(candidate)
    if len(sources) > MAX_DIFF_FILES:
        found.unchecked = f"{len(sources)} files may hold the diff"
        return found
    lines = list(_heredoc_lines(command))
    for source in sources:
        read, complete = _read_diff(source)
        lines += read
        if not complete and source in may_be_diff:
            found.unchecked = f"`{source}` has more than {DIFF_LIMIT} characters"
    raw_paths: list[str] = []
    seen_raw: set[str] = set()
    for index, line in enumerate(lines):
        following = lines[index + 1] if index + 1 < len(lines) else ""
        for raw in _diff_paths(line, following):
            # `a/x` and `b/x` of one file pair count once.
            key = raw[2:] if raw.startswith(("a/", "b/")) else raw
            if key not in seen_raw:
                seen_raw.add(key)
                raw_paths.append(raw)
    if len(raw_paths) > MAX_DIFF_PATHS:
        found.unchecked = f"the diff changes {len(raw_paths)} files"
        return found
    unique_bases = list(dict.fromkeys(bases))
    seen: set[Path] = set()
    for raw in raw_paths:
        parts = [part for part in raw.split("/") if part]
        if not parts:
            continue
        candidates = {"/".join(parts[k:]) for k in range(min(MAX_STRIP, len(parts) - 1) + 1)}
        candidates.add(parts[-1])
        for candidate in candidates:
            for base in unique_bases:
                target = _absolute(candidate, base)
                if target is not None and target not in seen:
                    seen.add(target)
                    found.paths.append(target)
    return found


def _read_diff(source: Path) -> tuple[list[str], bool]:
    """Read the lines of a diff file.

    Args:
        source: The file, absolute.

    Returns:
        The lines of its first `DIFF_LIMIT` characters, and whether that is the whole file.
        ([], True) when it cannot be read.
    """
    try:
        with open(source, encoding="utf-8", errors="replace") as handle:
            text = handle.read(DIFF_LIMIT + 1)
    except OSError:
        return [], True
    return text[:DIFF_LIMIT].splitlines(), len(text) <= DIFF_LIMIT


def _heredoc_lines(command: str) -> list[str]:
    """Return the lines of the heredocs in `command`, which may carry a diff (D173).

    Args:
        command: The command as written.

    Returns:
        Every line after the first line that holds a `<<`, or [] when there is none.
    """
    lines = command.splitlines()
    for index, line in enumerate(lines):
        if "<<" in line:
            return lines[index + 1 :]
    return []


def _diff_paths(line: str, following: str) -> list[str]:
    """Return the files a diff header line names (D169, D172, D174).

    Args:
        line: One line of the diff.
        following: The next line. `--- x` and `*** x` (a context diff) count only when the
            next line starts with `+++ ` or `--- `, so that a removed or changed line of code
            inside a hunk is not taken for a file name.

    Returns:
        The paths as written (prefix included, quotes removed and their escapes decoded);
        `/dev/null` is left out.
    """
    found: list[str] = []
    if line.startswith("+++ ") or (
        line.startswith(("--- ", "*** ")) and following.startswith(("+++ ", "--- "))
    ):
        found.append(line[4:].split("\t")[0].strip())
    elif line.startswith("diff --git "):
        found += line[len("diff --git ") :].split(" ")[-2:]
    elif line.startswith(("rename from ", "rename to ", "copy to ", "copy from ")):
        found.append(line.split(" ", 2)[2].strip())
    result: list[str] = []
    for path in found:
        if len(path) >= 2 and path[0] == '"' and path[-1] == '"':
            path = path[1:-1]
            try:
                # Git writes the bytes of the UTF-8 name as octal escapes: `\303\244` is one
                # character. unicode_escape gives one character per byte, escaped or not.
                unescaped = path.encode().decode("unicode_escape").encode("latin-1")
                path = unescaped.decode("utf-8", "replace")
            except UnicodeError:
                pass  # no quoting of git's: the text as it stands
        if path and path != "/dev/null":
            result.append(path)
    return result


def _path_literals(code: str) -> list[str]:
    """Return the quoted literals of `code` that look like paths (D167, D174).

    Args:
        code: Source code, or a command holding some.

    Returns:
        The literals that contain "/" or start with "." or "~", each once, grouped by the kind
        of quote.
    """
    found: list[str] = []
    for quote in "'\"`":
        # Each kind of quote on its own, so that `"open('.env')"` yields `.env` as well.
        for match in re.finditer(quote + r"([^" + quote + r"\n]{1,4096})" + quote, code):
            literal = match.group(1)
            if ("/" in literal or literal.startswith((".", "~"))) and literal not in found:
                found.append(literal)
    return found


def _is_calu_compose(path: Path) -> bool:
    """Tell whether `path` is calu's own compose file, by its content (D174).

    `docker compose -f local-compose.yml down -v` from calu's db folder names neither the
    container nor the project, so the name in the command is not enough; the file itself says
    `name: calu-db`.

    Args:
        path: A path a command names.

    Returns:
        True for a readable YAML file named like a compose file that has the line
        `name: calu-db` in its first 4096 characters.
    """
    if not re.search(r"compose.*\.ya?ml$", path.name) or not path.is_file():
        return False
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            head = handle.read(4096)
    except OSError:
        return False
    return re.search(r"(?m)^name:\s*[\"']?calu-db[\"']?\s*$", head) is not None
