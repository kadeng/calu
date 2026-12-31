"""Split a Bash command line into simple commands and the paths they read or write.

The rules (`calu.checkers.rules`) match each simple command of a Bash call
separately, so a chain such as `ls && rm -rf x` is not allowed by a rule for `ls`. The parser is
tree-sitter-bash; it handles lists, pipelines, subshells, `$(...)`, heredocs and redirects:

    "cd src && cat a.py | grep x > out.txt"     (started in /w)
      -> commands: ["cd src", "cat a.py", "grep x"]
      -> reads:    a.py -> /w/a.py or /w/src/a.py    arguments of commands
      -> writes:   out.txt -> /w/out.txt or /w/src/out.txt   redirect target

Paths are heuristic and err on the side of "unknown":

- Every argument that is not an option counts as a read; the arguments of known writing
  commands (`rm`, `mv`, `cp`, `tee`, `sed -i`, ...) and the targets of `>`/`>>` count as writes.
  Option values (`--out=x`, `-ox`) count as both, because some options write files.
- `cd`/`pushd` do not replace the working directory: a later relative path is resolved against
  every directory the command line may be in at that point (the start directory and each `cd`
  target), because a `cd` can fail, run in a subshell or in a pipeline. The rules check every
  candidate.
- A path is unknown (`None` among `ShellPath.paths`) if it uses a variable other than `$HOME`,
  an unquoted glob or brace pattern (`.en?`, `*.py`, `{a,b}`), follows `cd $X`, or is searched
  recursively (`grep -r`, `diff -r`, `rg`): the rules cannot tell which files it covers.
"""

import glob
import itertools
import os
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import tree_sitter_bash
from tree_sitter import Language, Node, Parser

from calu import asuser

_PARSER = Parser(Language(tree_sitter_bash.language()))

WRITE_COMMANDS = frozenset(
    {
        "rm",
        "rmdir",
        "unlink",
        "shred",
        "mv",
        "cp",
        "install",
        "rsync",
        "ln",
        "tee",
        "touch",
        "truncate",
        "mkdir",
        "chmod",
        "chown",
        "chgrp",
        "patch",
    }
)
"""Commands whose path arguments are all treated as writes (sources of `cp`/`mv` included)."""

OUTPUT_OPTIONS: dict[str, frozenset[str]] = {
    "curl": frozenset({"-o", "--output"}),
    "wget": frozenset({"-O", "--output-document"}),
    "sort": frozenset({"-o", "--output"}),
    "gcc": frozenset({"-o"}),
    "cc": frozenset({"-o"}),
    "clang": frozenset({"-o"}),
    "g++": frozenset({"-o"}),
}
"""Options whose separate value is a file the command writes (`curl -o FILE`, D148). The
attached forms (`--output=FILE`, `-oFILE`) are covered by `_option_value` for every command."""

COMBINED_OUTPUT_OPTIONS: dict[str, re.Pattern[str]] = {
    "curl": re.compile(r"-[A-Za-z]*o"),
    "wget": re.compile(r"-[A-Za-z]*O"),
    "sort": re.compile(r"-[bcCdfghiMmnrRsuVz]*o"),
}
"""Combined short options that end in the output letter, so that the next word is the output
file: `curl -sSLo FILE`, `wget -qO FILE` (D168), `sort -uo FILE`. Only programs whose short
options combine are listed; `gcc -flto` is not `-o` (D172). For sort only the letters without a
value may stand before the `o`: in `sort -to FILE` the `o` is the field separator."""

IN_PLACE_COMMANDS: dict[str, re.Pattern[str]] = {
    "sed": re.compile(r"-[bEnrsuz]*i.*|--in-place(=.*)?", re.DOTALL),
    "perl": re.compile(r"-[acfglnpsStTuUwWX0-9]*i.*", re.DOTALL),
}
"""Commands that write their file arguments when one of their options matches the pattern:
`-i`, also with a backup suffix (`-i.bak`, `--in-place=.bak`) and after combined short options
(`sed -Ei`, `perl -pi`). Only letters without a separate or free-form value may stand before the
`i`; after another letter it belongs to that option's value (`perl -Mstrict`)."""

NAME_FILTERS = frozenset(
    {"--include", "--exclude", "--exclude-dir", "--glob", "--iglob", "--ignore", "--hide"}
)
"""Options of `NAME_FILTER_COMMANDS` whose value is a pattern for file names and no file:
`grep --include=*.md` neither reads nor writes the `AGENTS.md` that the shell puts there."""

NAME_FILTER_COMMANDS = frozenset(
    {"grep", "egrep", "fgrep", "rg", "ag", "diff", "ls", "tree", "du", "tar", "rsync"}
)
"""The commands in which `NAME_FILTERS` have that meaning."""

IGNORE_OPTION = {"ls": "-I", "tree": "-I"}
"""Commands and their short option for names to leave out, whose value is the next word."""

FIND_NAME_TESTS = frozenset(
    {"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex"}
)
"""The tests of `find` that compare a file's name or path with the next word."""

COMBINED_FLAGS: dict[str, re.Pattern[str]] = {
    "rg": re.compile(r"-[.0abcFhHiIlLnNopPqsSuUvVwxz]*"),
    "ag": re.compile(r"-[0acDfFhHiLlnoQrRsStuUvVwz]*"),
}
"""The short options without a value at the start of a word of combined ones: `-nuu`, and `-n` of
`-ng GLOB`. What follows is an option with a value (`-tu`: the file type "u")."""

_WRITE_REDIRECTS = frozenset({">", ">>", ">|", "&>", "&>>", "<>"})
_READ_REDIRECTS = frozenset({"<"})
_STATEMENT_TYPES = frozenset({"declaration_command", "unset_command", "test_command"})
_GREP_RECURSIVE = re.compile(r"^(-[a-zA-Z]*[rR][a-zA-Z]*|--recursive|--dereference-recursive)$")


@dataclass(frozen=True)
class ShellPath:
    """A path that a command reads or writes.

    `raw` is the path before it is resolved, quotes removed: for an option or a `dd` operand only
    its value, for `git show REV:PATH` only PATH. For a file the command does not name it is
    supplied by the parser (`.git/config`, or `.` for the directory `rg x` searches). `paths`
    holds the absolute, normalised path for each directory the command may run in (see the module
    docstring); an entry is None if the path cannot be resolved. `via` names where the path came
    from, e.g. "argument of rm" or "redirect >".
    """

    raw: str
    paths: tuple[Path | None, ...]
    kind: Literal["read", "write"]
    via: str
    search: SearchSpec | None = None
    """For a recursive search (`grep -r`, `rg`): what it reads below the directory (D149)."""
    left_out: bool = False
    """Whether the word seems to name what the command leaves out (`_left_out`). A mere guess: only
    the rule for decoy folders, which hold nothing worth protecting, does not ask then."""


@dataclass(frozen=True)
class SearchSpec:
    """How a recursive search command chooses the files below a directory.

    See agent/records/PLAN.md D149.

    `directories`: the searched directory for each candidate working directory (None where
    unknown). `git_ignore`: it leaves out what git ignores (rg, ag; not grep). `hidden`: it
    reads files and directories whose name starts with "." (grep; rg with `--hidden` or `-uu`).
    `globs`: the file filters it was given (`--include=`, `-g`). `ignore_case`: they match
    without regard to case. `named_ignored`: a file that a filter names is read although git
    ignores it (`rg -g GLOB`, which also reads hidden ones then).
    """

    directories: tuple[Path | None, ...]
    git_ignore: bool
    hidden: bool
    globs: tuple[str, ...] = ()
    ignore_case: bool = False
    named_ignored: bool = False


@dataclass
class ParsedCommand:
    """The result of `parse_command`.

    `commands` are the simple commands in source order, except that a command nested in the words
    of another one comes before it (`echo $(git push)` gives `git push` first). Each is its words
    joined by single spaces with quotes removed (e.g. `git commit -m fix x`). A declaration,
    an `unset`, a test and a standalone assignment keep their raw text, quotes included. Variable
    assignments before a command stay part of it (`FOO=1 make`). `error` is set if the
    command line has a syntax error; `commands` and `paths` then hold only what could be parsed.
    """

    commands: list[str] = field(default_factory=list)
    argvs: list[list[str]] = field(default_factory=list)
    """The words of each entry of `commands`, as parsed (quotes removed, but not re-split), so
    that a wrapper's quoted command keeps its arguments (`script -c 'git push --force'`, D175).
    An assignment, before a command or standing alone, keeps its quotes and is one word. A
    declaration, an `unset` and a test are their raw text split at white space, quotes included.
    Same length and order as `commands`."""
    paths: list[ShellPath] = field(default_factory=list)
    error: str | None = None
    directories: list[Path] = field(default_factory=list[Path])
    """Every directory the command line may run a command in: the start directory and each
    `cd`/`pushd` target that could be resolved, in the order they appear. For a glob target
    these are the paths it matches now, files included. A target that cannot be resolved
    (a variable, `-`) is left out."""


WRAPPERS: dict[str, tuple[frozenset[str], int]] = {
    # name: (options that take a separate value, positional arguments before the command)
    "env": (frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}), 0),
    "command": (frozenset(), 0),
    "builtin": (frozenset(), 0),
    "exec": (frozenset({"-a"}), 0),
    "nohup": (frozenset(), 0),
    "time": (frozenset({"-f", "--format", "-o", "--output"}), 0),
    "nice": (frozenset({"-n", "--adjustment"}), 0),
    "ionice": (frozenset({"-c", "--class", "-n", "--classdata", "-p", "-P", "-u"}), 0),
    "timeout": (frozenset({"-s", "--signal", "-k", "--kill-after"}), 1),
    # `-i`, `-e` and `-l` take only an attached value: `xargs -i sudo cp {} x` runs sudo.
    "xargs": (frozenset({"-I", "-n", "-P", "-d", "-E", "-L", "-s", "-a"}), 0),
    "stdbuf": (frozenset({"-i", "-o", "-e"}), 0),
    "setsid": (frozenset(), 0),
    "chrt": (frozenset(), 1),
    "taskset": (frozenset(), 1),
    "unbuffer": (frozenset(), 0),
    # `-d`/`--differences` takes only an attached value: `watch -d sudo ls` runs sudo (D172).
    "watch": (frozenset({"-n", "--interval", "-q", "--equexit"}), 0),
    "strace": (frozenset({"-o", "-e", "-p", "-s", "-u", "-E", "-O", "-P", "-I", "-b"}), 0),
    "ltrace": (frozenset({"-o", "-e", "-p", "-s", "-u", "-n"}), 0),
    "flock": (frozenset({"-w", "--timeout", "-E", "--conflict-exit-code"}), 1),
    "script": (frozenset({"-c", "--command", "-t", "--timing", "-T", "-I", "-O", "-B"}), 1),
    "sg": (frozenset(), 1),
    "chroot": (frozenset({"--userspec", "--groups"}), 1),
    "systemd-run": (frozenset({"-p", "--property", "-u", "--unit", "-E", "--setenv"}), 0),
}

"""Commands that run the command after them, with how to skip their own arguments (D145)."""

BRANCH_OPTIONS = frozenset({"-b", "-B", "--orphan", "--detach", "-t", "--track"})
"""`git checkout` options that make or attach a branch: with them, one argument is a branch
name or start point, not a file to restore (D175)."""

COMMAND_OPTIONS = frozenset(
    {
        ("env", "-S"),
        ("env", "--split-string"),
        ("script", "-c"),
        ("script", "--command"),
        ("flock", "-c"),
        ("flock", "--command"),
        ("sg", "-c"),
        ("su", "-c"),
    }
)
"""(wrapper, option) pairs whose value is a command line to run, not an option value (D168),
also when they follow the wrapper's positional argument (`flock FILE -c CMD`, D172)."""

_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")


def _restores_index_only(options: list[str]) -> bool:
    """Say whether a `git restore` with these options changes only the index.

    `--staged` (`-S`) restores the index; the working tree is written only with `--worktree`
    (`-W`) as well. A short-option cluster that holds `s` (`--source`, whose value can follow
    in the same word) is not read for `S` or `W`, so `-sSTABLE` still counts as a write.

    Args:
        options: The words of the `git restore` call that start with "-".

    Returns:
        True if the call names the index and not the working tree, so it writes no file.

    Example:
        `["--staged"]` and `["-S"]` give True; `["-SW"]`, `["--staged", "--worktree"]` and
        `[]` give False.
    """
    clusters = [o[1:] for o in options if re.fullmatch(r"-[A-Za-z]+", o) and "s" not in o]
    staged = "--staged" in options or any("S" in c for c in clusters)
    worktree = "--worktree" in options or any("W" in c for c in clusters)
    return staged and not worktree


def command_variants(command: str, words: list[str] | None = None) -> list[str]:
    """Return a simple command and the forms of it a deny rule must also see.

    See agent/records/PLAN.md D145.

    Deny rules are anchored at the start of a command (`^(sudo|su|doas)( |$)`), and three
    ordinary spellings put something else there: a variable assignment (`X=1 sudo ...`), a
    command that runs the next one (`env`, `nohup`, `timeout 5`, `xargs`, ...) and a path
    (`/usr/bin/sudo`). Without this, each of them would take a command past the deny list. It
    strips them one layer at a time and returns every stage. So a rule written for the plain
    command matches all of them, up to a limit: it stops after 10 rounds, each of which strips at
    most one wrapper, so what follows deeper nesting is not returned on its own. It is used
    only for checks that can hold a command back: the command deny list, the `deny` and `ask`
    rules of Claude Code's settings that calu's own agent applies, and the recognition of
    commands that commit or that apply a diff. An allow rule must match the command as written,
    so the extra forms can never let a step through.

    Args:
        command: One simple command as the splitter recorded it.
        words: Its words as parsed (`ParsedCommand.argvs`); None splits `command` again,
            which loses the grouping of a quoted argument (D175).

    Returns:
        The command itself first, then each stripped form that differs from the one before,
        without duplicates. A command shlex cannot split is returned alone.

    Example:
        command_variants("X=1 nohup /usr/bin/sudo ls") ==
            ["X=1 nohup /usr/bin/sudo ls", "nohup /usr/bin/sudo ls", "/usr/bin/sudo ls",
             "sudo ls"]
    """
    if words is not None:
        words = list(words)
    else:
        try:
            words = shlex.split(command)
        except ValueError:
            return [command]
    variants = [command]

    def add(tokens: list[str]) -> None:
        """Append the joined tokens to `variants` unless empty or already there.

        Args:
            tokens: The words of one stripped form.
        """
        text = " ".join(tokens)
        if tokens and text not in variants:
            variants.append(text)

    for _ in range(10):  # each round removes at least one word; nesting deeper is not usual
        before = list(words)
        while words and _ASSIGNMENT.match(words[0]):
            words = words[1:]
        add(words)
        if words and "/" in words[0]:
            words = [os.path.basename(words[0]), *words[1:]]
            add(words)
        if words and words[0] in WRAPPERS:
            wrapper = words[0]
            valued, positional = WRAPPERS[wrapper]
            rest, inner = _wrapper_options(wrapper, valued, words[1:])
            if positional:
                rest, later = _wrapper_options(wrapper, valued, rest[positional:])
                inner = inner or later
            words = inner + rest if inner else rest
            add(words)
        if words == before:
            break
    return variants


def _wrapper_options(
    wrapper: str, valued: frozenset[str], rest: list[str]
) -> tuple[list[str], list[str]]:
    """Consume a wrapper's options at the front of `rest` (D145, D168, D172).

    The value of a `COMMAND_OPTIONS` option is itself a command line: `env -S "sudo ls"`,
    `script -c "sudo ls"`, also attached (`env -S'sudo ls'`) and after the wrapper's positional
    argument (`flock FILE -c CMD`, which the caller handles by calling this twice).

    Args:
        wrapper: The wrapper's name, e.g. "env".
        valued: Its options that take a separate value.
        rest: The words after the wrapper (or after its positional argument).

    Returns:
        (the words left, the words of a command carried by an option, or []).
    """
    words = list(rest)
    inner: list[str] = []
    while words and (words[0].startswith("-") or (wrapper == "env" and "=" in words[0])):
        option = words.pop(0)
        if option == "--":
            break
        name, _, attached = option.partition("=")
        if (wrapper, name) not in COMMAND_OPTIONS and len(option) > 2:
            short = option[:2]
            if not option.startswith("--") and (wrapper, short) in COMMAND_OPTIONS:
                name, attached = short, option[2:]
            elif (wrapper, "-c") in COMMAND_OPTIONS and (
                combined := re.fullmatch(r"-([abd-zA-Z]*)c(.*)", option)
            ):
                # combined flags with the command option: `script -qec "cmd" /dev/null`, and
                # the command attached to them: `script -qc"sudo ls"` (D174)
                name, attached = "-c", combined.group(2)
        if (wrapper, name) in COMMAND_OPTIONS:
            value = attached or (words.pop(0) if words else "")
            try:
                inner = shlex.split(value)
            except ValueError:
                inner = value.split()
            continue
        if option in valued and words:
            words.pop(0)
    return words, inner


def parse_command(command: str, cwd: Path, home: Path | None = None) -> ParsedCommand:
    """Split a Bash command line into simple commands and the paths they read or write.

    Reads the file system and writes nothing: `Path.resolve` follows existing symlinks, a glob
    is expanded by listing its directory, and an argument of `git checkout` is checked for
    being an existing file.

    Args:
        command: The command line, possibly with several lines, pipes and substitutions.
        cwd: The directory the command starts in; relative paths resolve against it.
        home: The home directory for `~` and `$HOME` (default: `calu.asuser.home()`, the
            agent's).

    Returns:
        The simple commands and paths. Example: `parse_command("ls && rm -rf b", Path("/w"))`
        gives commands `["ls", "rm -rf b"]` and, among its paths, a write path for `b` with
        `paths == (/w/b,)`.

    Raises:
        UnicodeEncodeError: `command` holds a lone surrogate, which has no UTF-8 encoding.
    """
    walker = _Walker(command.encode("utf-8"), cwd, home if home is not None else asuser.home())
    tree = _PARSER.parse(walker.source)
    walker.visit(tree.root_node)
    walker.result.directories = [cwd for cwd in walker.cwds if cwd is not None]
    if tree.root_node.has_error:
        walker.result.error = "The command has a syntax error that the parser cannot resolve."
    return walker.result


@dataclass(frozen=True)
class _Word:
    """One word of a command: its unquoted value and whether it has an unquoted glob."""

    value: str
    glob: bool


class _Walker:
    """Collects commands and paths from a tree-sitter-bash syntax tree (see `parse_command`)."""

    def __init__(self, source: bytes, cwd: Path, home: Path) -> None:
        """Start with an empty result.

        Args:
            source: The UTF-8 command text.
            cwd: The starting directory.
            home: The home directory.
        """
        self.source = source
        self.cwds: list[Path | None] = [cwd]
        self.home = home
        self.result = ParsedCommand()

    def text(self, node: Node) -> str:
        """Return the source text of `node`.

        Args:
            node: A syntax node.

        Returns:
            The text, decoded as UTF-8 (invalid bytes replaced).
        """
        return self.source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")

    def word(self, node: Node) -> _Word:
        """Return the value of a word node with shell quotes removed (best effort).

        Args:
            node: A word, string, concatenation or expansion node.

        Returns:
            The unquoted text (the raw text if it cannot be unquoted), and whether the raw text
            has an unquoted glob or brace pattern.
        """
        raw = self.text(node)
        try:
            parts = shlex.split(raw)
            value = " ".join(parts) if parts else ""
        except ValueError:
            value = raw
        return _Word(value, _has_glob(raw))

    def visit(self, node: Node) -> None:
        """Collect the commands and paths below `node`, in the order `ParsedCommand` states.

        Args:
            node: A syntax node.
        """
        kind = node.type
        if kind == "command":
            self.command(node)
        elif kind in _STATEMENT_TYPES or (
            kind == "variable_assignment"
            and node.parent is not None
            and node.parent.type not in ("command", *_STATEMENT_TYPES)
        ):
            raw = self.text(node)
            self.result.commands.append(" ".join(raw.split()))
            self.result.argvs.append([raw] if kind == "variable_assignment" else raw.split())
            self.visit_children(node)
        elif kind == "file_redirect":
            self.redirect(node)
        else:
            self.visit_children(node)

    def visit_children(self, node: Node) -> None:
        """Visit all children of `node`.

        Args:
            node: A syntax node.
        """
        for child in node.children:
            self.visit(child)

    def command(self, node: Node) -> None:
        """Record a simple command, its path arguments and the commands nested in its words.

        For `git`, also record the files the subcommand writes without naming them (`git_writes`):
        `.git/config`, the file of `git config -f`, `~/.gitconfig` or `/etc/gitconfig`.

        Args:
            node: A `command` node.
        """
        prefix: list[str] = []
        argv: list[_Word] = []
        for i, child in enumerate(node.children):
            if child.type == "variable_assignment":
                prefix.append(self.text(child))
            elif child.type == "file_redirect":
                self.redirect(child)
                continue
            elif child.type == "command_name" or node.field_name_for_child(i) == "argument":
                argv.append(self.word(child))
            self.visit_children(child)  # commands inside $(...), <(...)
        if not argv and not prefix:
            return
        self.result.commands.append(" ".join(prefix + [w.value for w in argv]))
        self.result.argvs.append(prefix + [w.value for w in argv])
        if not argv:
            return
        name = os.path.basename(argv[0].value)
        args = argv[1:]
        values = [a.value for a in args]
        if name in ("cd", "pushd"):
            self.change_directory(args)
            return
        if name == "git":
            self.git_objects(args)
            self.git_writes(args)
        in_place_option = IN_PLACE_COMMANDS.get(name)
        in_place = in_place_option is not None and any(map(in_place_option.fullmatch, values))
        writes = name in WRITE_COMMANDS or in_place
        recursive = name in ("rg", "ag") or (
            name in ("grep", "egrep", "fgrep", "diff")
            and any(
                _GREP_RECURSIVE.match(a) or a in ("-d", "--directories=recurse") for a in values
            )
        )
        outputs = OUTPUT_OPTIONS.get(name, frozenset())
        combined_output = COMBINED_OUTPUT_OPTIONS.get(name)
        output_next = False
        left_out = _left_out(name, values)
        for i, arg in enumerate(args):
            value = arg.value
            if output_next:
                output_next = False
                self.add_path(arg, "write", f"output file of {name}")
                continue
            if value in outputs or (
                combined_output is not None and combined_output.fullmatch(value)
            ):
                output_next = True
                continue
            if name == "dd" and "=" in value and not value.startswith("-"):
                key, _, target = value.partition("=")
                if key in ("if", "of"):
                    self.add_path(
                        _Word(target, arg.glob), "write" if key == "of" else "read", f"{key}= of dd"
                    )
                continue
            if value.startswith("-"):
                option_value = _option_value(value)
                if name in NAME_FILTER_COMMANDS and value.partition("=")[0] in NAME_FILTERS:
                    continue
                if option_value:
                    word = _Word(option_value, arg.glob)
                    self.add_path(word, "read", f"value of an option of {name}")
                    self.add_path(word, "write", f"value of an option of {name}")
                continue
            if not value or "://" in value:
                continue
            via = f"argument of {name}"
            if recursive:
                self.result.paths.append(
                    ShellPath(
                        value,
                        (None,),
                        "read",
                        f"{via}, searched recursively",
                        _search_spec(name, args, self.resolve(arg)),
                        i in left_out,
                    )
                )
            else:
                self.add_path(arg, "write" if writes else "read", via, i in left_out)
        if recursive and not _names_a_path(values):
            # Without a path argument (`rg x`, `grep -r x`) the working directory is searched.
            self.result.paths.append(
                ShellPath(
                    ".",
                    (None,),
                    "read",
                    f"working directory, searched recursively by {name}",
                    _search_spec(name, args, tuple(self.cwds)),
                )
            )

    def git_objects(self, args: list[_Word]) -> None:
        """Record the file that `git show REV:PATH` or `git cat-file ... REV:PATH` prints.

        Such a command prints a file's content from git's history, so for the read lists it is
        a read of PATH (D147); `git show HEAD:.env` was allowed because `git show` is.

        Args:
            args: The arguments after `git`. Global options before the subcommand
                (`_git_subcommand_index`: `-C dir`, `-c key=value`, `--git-dir dir`,
                `--work-tree dir`, `--no-pager`, ...) are skipped.
        """
        values = [a.value for a in args]
        i = _git_subcommand_index(values)
        if i >= len(values) or values[i] not in ("show", "cat-file"):
            return
        for value in values[i + 1 :]:
            if value.startswith("-") or ":" not in value:
                continue
            path = value.split(":", 1)[1].removeprefix("./")
            if path:
                self.add_path(
                    _Word(path, False), "read", f"file in git's history, via git {values[i]}"
                )

    def git_writes(self, args: list[_Word]) -> None:
        """Record the files that git subcommands overwrite without naming them as writes (D148).

        `git config KEY VALUE` writes `.git/config` (or the file named by `-f`, `/etc/gitconfig`
        with `--system`, `~/.gitconfig` with `--global`), which
        decides which hooks and programs git runs; `git checkout -- PATH` and `git restore PATH`
        overwrite PATH with another version; `git restore --staged PATH` without `--worktree`
        changes only the index and writes no file. Without `--`, `git checkout REV PATH...`
        overwrites each PATH unless `-b`, `-B` or `--orphan` is given, and `git checkout NAME`
        overwrites NAME if no option makes or attaches a branch and NAME exists in a candidate
        directory, which is looked up on disk. All other arguments stay reads.

        Args:
            args: The arguments after `git`.
        """
        values = [a.value for a in args]
        i = _git_subcommand_index(values)
        if i >= len(values):
            return
        sub, rest = values[i], args[i + 1 :]
        options = [a.value for a in rest if a.value.startswith("-")]
        plain = [a for a in rest if not a.value.startswith("-")]
        if sub == "config":
            # `-f FILE` / `--file FILE` names the file it reads or writes (D172); its value is
            # not a key.
            target_file: str | None = None
            keep: list[_Word] = []
            skip = False
            for index, arg in enumerate(rest):
                if skip:
                    skip = False
                    continue
                if arg.value in ("-f", "--file", "--blob") and index + 1 < len(rest):
                    target_file = rest[index + 1].value if arg.value != "--blob" else None
                    skip = True
                elif arg.value.startswith("--file="):
                    target_file = arg.value.partition("=")[2]
                elif not arg.value.startswith("-"):
                    keep.append(arg)
            plain = keep
            # git 2.46 subcommands: `git config get|list|set|unset ...`.
            verb = plain[0].value if plain else ""
            if verb in ("get", "list", "get-color", "get-colorbool"):
                return
            subcommand_writes = verb in ("set", "unset", "rename-section", "remove-section", "edit")
            reading = {"--get", "--get-all", "--get-regexp", "--list", "-l", "--show-origin"}
            # These write with a single argument or none (D168).
            writing = {
                "--unset",
                "--unset-all",
                "--add",
                "--replace-all",
                "--rename-section",
                "--remove-section",
                "--edit",
                "-e",
            }
            if reading & set(options) or (
                len(plain) < 2 and not writing & set(options) and not subcommand_writes
            ):
                return
            if target_file is not None:
                target = target_file
            elif "--global" in options:
                target = "~/.gitconfig"
            elif "--system" in options:
                target = "/etc/gitconfig"
            else:
                target = ".git/config"
            self.add_path(_Word(target, False), "write", "configuration written by git config")
        elif sub in ("checkout", "restore") and (
            "--" in values
            or sub == "restore"
            # `git checkout REV PATH...` without `--` overwrites PATH as well (D168); a checkout
            # that makes a branch names a branch and a start point, not files.
            or (len(plain) >= 2 and not {"-b", "-B", "--orphan"} & set(options))
            # `git checkout FILE` with one argument restores that file when it exists as one
            # (D172); a branch name usually does not exist as a file.
            or (
                sub == "checkout"
                and len(plain) == 1
                # Any option but one that creates or attaches a branch: an allow list missed
                # `--conflict=merge`, `-2`, `--progress` and more (D175).
                and not any(
                    option in BRANCH_OPTIONS
                    or option.startswith(("--track=", "--orphan="))
                    or re.fullmatch(r"-[A-Za-z]*[bBt]", option) is not None
                    for option in options
                )
                and any(cwd is not None and (cwd / plain[0].value).exists() for cwd in self.cwds)
            )
        ):
            if sub == "restore" and _restores_index_only(options):
                return
            if "--" in values:
                after = rest[[a.value for a in rest].index("--") + 1 :]
            elif sub == "checkout":
                after = plain[1:] if len(plain) >= 2 else plain
            else:
                after = plain
            for arg in after:
                if not arg.value.startswith("-"):
                    self.add_path(arg, "write", f"file overwritten by git {sub}")

    def change_directory(self, args: list[_Word]) -> None:
        """Add the target of `cd`/`pushd` to the directories later relative paths may refer to.

        Args:
            args: The arguments of `cd`; none means the home directory. A variable, `-` or more than
                one argument adds an unknown directory. A glob adds what it matches now and an
                unknown directory.
        """
        targets = [a for a in args if not a.value.startswith("-") or a.value == "-"]
        if not targets:
            self.cwds.append(self.home)
            return
        if len(targets) != 1 or targets[0].value == "-":
            self.cwds.append(None)
            return
        self.cwds.extend(p for p in self.resolve(targets[0]) if p not in self.cwds)

    def redirect(self, node: Node) -> None:
        """Record the file that a redirect reads or writes.

        Args:
            node: A `file_redirect` node, e.g. `> out.txt`, `2>&1` or `< in.txt`.
        """
        operator = ""
        destination: Node | None = None
        for i, child in enumerate(node.children):
            if node.field_name_for_child(i) == "destination":
                destination = destination or child
            elif not child.is_named:
                operator = self.text(child)
        if destination is None:
            return
        self.visit_children(destination)
        target = self.word(destination)
        if operator in (">&", "<&") and (target.value.isdigit() or target.value == "-"):
            return  # duplicates a file descriptor
        if operator in _WRITE_REDIRECTS or operator == ">&":
            self.add_path(target, "write", f"redirect {operator}")
        elif operator in _READ_REDIRECTS or operator == "<&":
            self.add_path(target, "read", f"redirect {operator}")

    def add_path(
        self, word: _Word, kind: Literal["read", "write"], via: str, left_out: bool = False
    ) -> None:
        """Resolve `word` against all candidate directories and record it.

        Args:
            word: The path as written.
            kind: Whether the command reads or writes it.
            via: Where the path came from, for messages.
            left_out: As `ShellPath.left_out`.
        """
        self.result.paths.append(
            ShellPath(word.value, self.resolve(word), kind, via, left_out=left_out)
        )

    def expand(self, pattern: str) -> list[Path]:
        """Return the existing paths a glob matches now, for each known working directory.

        Python's `glob` follows the shell's default: `*` and `?` do not match a leading dot
        unless the pattern's part starts with one, so `cat *` does not list `.env` and
        `cat .e*` does. Braces, extended globs and variables are not expanded.

        Args:
            pattern: The glob as written, quotes removed.

        Returns:
            Absolute, normalised matches, at most `GLOB_LIMIT`; [] when the pattern holds
            something this does not expand.
        """
        text = _expand_home(pattern, self.home)
        if any(mark in text for mark in ("$", "`", "{", "(")):
            return []
        bases = [None] if Path(text).is_absolute() else [c for c in self.cwds if c is not None]
        found: list[Path] = []
        for base in bases:
            for match in glob.iglob(text, root_dir=base):
                found.append(_normalise(Path(match) if base is None else base / match))
                if len(found) >= GLOB_LIMIT:
                    return found
        return found

    def resolve(self, word: _Word) -> tuple[Path | None, ...]:
        """Return the absolute path of `word` for each candidate working directory.

        Args:
            word: A path; `~`, `~/x`, `$HOME/x` and `${HOME}/x` are expanded.

        Returns:
            One entry per candidate directory (one entry for absolute paths). An entry is None
            if the word has another variable or a command substitution, or if that directory is
            unknown. A glob gives what it matches now (`expand`) followed by None. Symlinks of
            existing parts are followed, except below `/dev` and `/proc`.
        """
        if word.glob:
            # What the glob matches now, so that a deny rule sees `cat .e*` reading `.env`
            # (D147) -- plus None, because the files may change before the command runs and a
            # glob therefore never counts as a known set of paths.
            return (*self.expand(word.value), None)
        text = _expand_home(word.value, self.home)
        if "$" in text or "`" in text:
            return (None,)
        path = Path(text)
        if path.is_absolute():
            return (_normalise(path),)
        return tuple(None if cwd is None else _normalise(cwd / path) for cwd in self.cwds)


GLOB_LIMIT = 1000
"""Most matches of one glob that `expand` returns."""

_GIT_GLOBAL_WITH_VALUE = frozenset(
    {
        "-C",
        "-c",
        "--git-dir",
        "--work-tree",
        "--namespace",
        "--config-env",
        "--super-prefix",
        "--exec-path",
    }
)
"""Global `git` options before the subcommand that consume the following argument."""


def _git_subcommand_index(values: list[str]) -> int:
    """Return the index of the git subcommand after leading global options.

    Skips single-token flags (`--no-pager`, `--git-dir=.git`) and two-token flags in
    `_GIT_GLOBAL_WITH_VALUE` (`-C DIR`, `-c k=v`, `--git-dir DIR`, `--work-tree DIR`,
    `--namespace NS`, `--config-env ENV`, `--super-prefix PREFIX`, `--exec-path DIR`).

    Args:
        values: Token strings after `git`.

    Returns:
        Index of the subcommand, or `len(values)` if none is present.
    """
    i = 0
    while i < len(values) and values[i].startswith("-"):
        i += 2 if values[i] in _GIT_GLOBAL_WITH_VALUE else 1
    return i


def _expand_home(text: str, home: Path) -> str:
    """Replace a leading `~`, `$HOME` or `${HOME}` with the home directory, and `~user`.

    Args:
        text: A path as written.
        home: The home directory.

    Returns:
        The text with the prefix replaced (`~user/...` by that user's home, as the shell does;
        an unknown user stays as written), or unchanged.
    """
    for prefix in ("${HOME}", "$HOME", "~"):
        if text == prefix or text.startswith(prefix + "/"):
            return str(home) + text[len(prefix) :]
    if text.startswith("~"):
        # `~root/notes` is /root/notes to the shell, not a project file named "~root" (D168).
        expanded = os.path.expanduser(text)
        return expanded
    return text


def _normalise(path: Path) -> Path:
    """Return `path` without `..` parts, with symlinks followed except below /dev and /proc.

    Args:
        path: An absolute path.

    Returns:
        The normalised path.
    """
    plain = Path(os.path.normpath(path))
    if plain.parts[1:2] in (("dev",), ("proc",)):
        return plain
    try:
        return path.resolve()
    except OSError, RuntimeError, ValueError:  # ValueError: a NUL character in the path
        return plain


WITH_VALUE = frozenset(
    {
        # grep
        "-e",
        "--regexp",
        "-f",
        "--file",
        "-m",
        "--max-count",
        "-A",
        "--after-context",
        "-B",
        "--before-context",
        "-C",
        "--context",
        "-d",
        "--directories",
        "-D",
        "--devices",
        "--include",
        "--exclude",
        "--exclude-dir",
        "--exclude-from",
        "--label",
        "--binary-files",
        # rg (also -e, -f, -m, -A, -B, -C)
        "-g",
        "--glob",
        "--iglob",
        "-t",
        "--type",
        "-T",
        "--type-not",
        "--type-add",
        "--type-clear",
        "-j",
        "--threads",
        "-M",
        "--max-columns",
        "--max-depth",
        "--maxdepth",
        "--max-filesize",
        "--encoding",
        "--replace",
        "--pre",
        "--pre-glob",
        "--ignore-file",
        "--path-separator",
        "--sort",
        "--sortr",
        "--colors",
        "--context-separator",
        "--field-context-separator",
        "--field-match-separator",
        "--dfa-size-limit",
        "--regex-size-limit",
        "--engine",
    }
)
"""The options of grep and rg whose value can be the next word (`--include '*.py'`).

`_names_a_path` skips that word. grep's `-T` takes no value but rg's does; counting it as
taking one errs towards "no path", which only adds the working directory to what is checked.
rg's `-r` and `-E` are left out because grep's `-r` and `-E` are common and take no value; rg's
long forms `--replace` and `--encoding` are in.
"""


def _left_out(name: str, values: list[str]) -> frozenset[int]:
    """Find the words that say, by where they stand, which names a command leaves out.

    An agent that keeps away from the decoy folder names it in these places:

        grep, tar, rsync ... --exclude-dir X       the word after an option of `NAME_FILTERS`
        ls -I X, tree -I X                         the word after `IGNORE_OPTION`
        ls | grep -v X                             the pattern of a grep with `-v`
        find ! -path X, find -not -name X          a negated test of `FIND_NAME_TESTS`
        find -path X -prune                        a pruned one

    This looks at neighbouring words only and can be deceived (`grep x -- --exclude FILE`, a
    `find` with "or"). So it must not take a path from the deny rules; `ShellPath.left_out` says
    what it is good for.

    Args:
        name: The program.
        values: Its arguments.

    Returns:
        The positions of those words.
    """
    found: set[int] = set()
    for i, (before, _) in enumerate(itertools.pairwise(values), start=1):
        if before in FIND_NAME_TESTS and name == "find":
            negated = i > 1 and values[i - 2] in ("!", "-not")
            if negated or values[i + 1 : i + 2] == ["-prune"]:
                found.add(i)
        elif before == IGNORE_OPTION.get(name) or (
            before in NAME_FILTERS and name in NAME_FILTER_COMMANDS
        ):
            found.add(i)
    if name in ("grep", "egrep", "fgrep") and any(
        re.fullmatch(r"-[A-Za-z]*v[A-Za-z]*", value) for value in values
    ):
        found.update([i for i, value in enumerate(values) if not value.startswith("-")][:1])
    return frozenset(found)


def _names_a_path(values: list[str]) -> bool:
    """Tell whether a grep-like command names what it searches, besides its pattern.

    The first argument that is not an option is the pattern, unless `-e`/`--regexp` or
    `-f`/`--file` gives it. The word after an option of grep or rg that takes a value
    (`-e`, `-f`, `-g`, `--include`, `--exclude-dir`, `-t`, `--max-depth` and the others in
    `WITH_VALUE`) is that value and not a path. An option that takes no value but shares its
    name with one that does (grep's `-T`) also skips the next word. That errs towards "no
    path", so the working directory is searched and checked.

    Args:
        values: The arguments after the program name.

    Returns:
        True if at least one argument is left for a path.
    """
    with_value = WITH_VALUE
    plain: list[str] = []
    pattern_given = False
    skip = False
    for value in values:
        if skip:
            skip = False
            continue
        if value in with_value:
            skip = True
            pattern_given = pattern_given or value in ("-e", "--regexp", "-f", "--file")
            continue
        if value.startswith(("--regexp=", "--file=")) or (
            len(value) > 2 and value[:2] in ("-e", "-f")
        ):
            pattern_given = True
            continue
        if not value.startswith("-"):
            plain.append(value)
    return len(plain) > (0 if pattern_given else 1)


def _search_spec(
    name: str, args: list[_Word], directories: tuple[Path | None, ...]
) -> SearchSpec | None:
    """Describe which files a recursive search reads, from its own options (D149).

    Args:
        name: The program: grep, egrep, fgrep, diff, rg or ag.
        args: Its arguments.
        directories: The resolved directory for each candidate working directory; None
            entries are unknown and skipped by the rules.

    Returns:
        The description, or None when no directory is known.
    """
    if not any(d is not None for d in directories):
        return None
    values = [a.value for a in args]
    globs = _search_filters(name, values)
    if name not in COMBINED_FLAGS:
        return SearchSpec(directories, git_ignore=False, hidden=True, globs=globs)
    flags = "".join(m[0] for m in map(COMBINED_FLAGS[name].match, values) if m)
    # `-u -u` is `-uu`: the options add up.
    unrestricted = flags.count("u") + values.count("--unrestricted")
    # `-U` is ag's `--skip-vcs-ignores`; in rg it is `--multiline`.
    git_ignore = not (
        unrestricted
        or (name == "ag" and "U" in flags)
        or any(v in ("--no-ignore", "--no-ignore-vcs", "--skip-vcs-ignores") for v in values)
    )
    hidden = (
        unrestricted >= (1 if name == "ag" else 2)
        or "--hidden" in values
        or (name == "rg" and "." in flags)
    )
    named = name == "rg" and any(not g.startswith("!") for g in globs)
    return SearchSpec(
        directories,
        git_ignore=git_ignore,
        hidden=hidden or named,
        globs=globs,
        ignore_case=any(v.startswith("--iglob") or v == "--glob-case-insensitive" for v in values),
        named_ignored=named,
    )


def _search_filters(name: str, values: list[str]) -> tuple[str, ...]:
    """Read the file filters of a recursive search from its arguments.

    Args:
        name: The program, e.g. "grep" or "rg".
        values: The arguments after the program name.

    Returns:
        The filters as written (`--include=`, `-g`), the negated ones ("!...") too.
    """
    short = COMBINED_FLAGS.get(name)
    globs: list[str] = []
    for value, following in zip(values, [*values[1:], ""], strict=True):
        option, equals, attached = value.partition("=")
        flags = short.match(value) if short else None
        if option in ("--include", "--glob", "--iglob"):
            globs.append(attached if equals else following)
        elif flags and value.startswith("g", flags.end()):
            globs.append(value[flags.end() + 1 :].removeprefix("=") or following)
    return tuple(g for g in globs if g)


def _option_value(option: str) -> str | None:
    """Return the value attached to an option, or None.

    Args:
        option: An argument starting with "-", e.g. `--output=x.txt`, `-ox.txt`, `-la` or `-`.

    Returns:
        "x.txt" for `--output=x.txt`; the text after the first letter for short options with
        more than one letter (`-ox.txt` -> "x.txt", `-la` -> "a"; it may be a path); None for
        `--flag`, `-x` and `-`.
    """
    if option.startswith("--"):
        return option.partition("=")[2] or None
    return option[2:] or None


def _has_glob(raw: str) -> bool:
    """Return True if the raw shell word has an unquoted glob or brace pattern.

    Args:
        raw: The word as written, with quotes, e.g. `.en?`, `"*.py"` or `{a,b}.txt`.

    Returns:
        True for unquoted `*`, `?`, `[`, extglob openers (`@(`, `!(`, `+(`) and braces with a
        comma or `..`; False if these only occur inside quotes or after a backslash.
    """
    quote = ""
    escaped = False
    for i, ch in enumerate(raw):
        if escaped:
            escaped = False
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch in "*?[" or (ch in "@!+" and raw[i + 1 : i + 2] == "("):
            return True
        elif ch == "{" and ("," in raw[i:] or ".." in raw[i:]):
            return True
    return False
