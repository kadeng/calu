"""Which files and lines a tool call reads, for the spectator mode (requirement 110).

The `Read` tool names its file and lines itself. For a shell command, `reads_of` takes the
simple commands of `calu.checkers.shell.parse_command` in their order, follows `cd`, and
reads the usual commands that print a file or a part of it by heuristics, not by a full
model of each program:

| Command | Lines |
|---|---|
| `sed -n 'A,Bp' F`, `sed -n Ap F`, `'A,+Np'`, `'A,$p'` | A to B (A; A to A+N; to the end) |
| `head -n N F`, `head -N F` | 1 to N (10 without a number) |
| `tail -n N F`, `tail -N F`, `tail -n +A F` | the last N (from A to the end) |
| `awk 'NR>=A && NR<=B' F`, `awk 'NR==A' F`, `awk 'NR>A'` | A to B |
| `bat -r A:B F` (`batcat`, `--line-range`) | A to B |
| `cat F`, `nl F`, `less F`, `more F`, `bat F` | the whole file |

A command of the table without a file of its own (`cat F | sed -n 5,9p`) narrows the read
of the command directly before it. After any other command (`cat F | grep x | tail -n 5`,
`cat F && make | tail -n 5`) its input is not that read, and the read stays as it is. Whether
a pipe joins the two commands is not checked. A path counts only if it names an existing
file; a `sed` with `-i` writes and reads nothing here. No model is called.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from calu import asuser
from calu.checkers.shell import parse_command
from calu.harness.api import FileRead, ToolCall, ToolKind

MAX_READS = 8
"""Most reads `reads_of` gives for one tool call; the rest are left out."""

TAIL_COUNT_LIMIT = 50_000_000
"""Largest file in bytes whose lines `tail` reads are counted for; a larger one is shown
from its start."""

WHOLE_FILE = frozenset({"cat", "nl", "less", "more", "bat", "batcat"})
"""Commands that print every line of the files they name."""

_SED_RANGE = re.compile(r"^\s*(\d+)\s*(?:,\s*(\d+|\$|\+\d+))?\s*p\b")
_AWK_RANGE = re.compile(
    r"NR\s*(==|>=|>)\s*(\d+)(?:\s*&&\s*NR\s*(<=|<)\s*(\d+)|\s*,\s*NR\s*==\s*(\d+))?"
)
_BAT_RANGE = re.compile(r"^(\d*):(\d*)$")
_COUNT = re.compile(r"^-?(\d+)$")


@dataclass(frozen=True)
class ReadRange:
    """One file a tool call read, and which of its lines."""

    path: Path
    """The file, absolute."""
    start_line: int = 1
    """First line read, 1-based."""
    end_line: int | None = None
    """Last line read, inclusive; None for "to the end of the file"."""


def reads_of(call: ToolCall, cwd: Path) -> list[ReadRange]:
    """Say which files and lines a tool call reads.

    Side effects: looks at the file system (whether a path is a file; for `tail`, the
    file's lines are counted). Never raises for odd input: what it cannot read gives no
    entry.

    Args:
        call: The call.
        cwd: The directory a relative path resolves against, where the command starts.

    Returns:
        At most `MAX_READS` reads, in the order of the command line, without repeats; empty
        for another tool, a read call without a number of lines (such as `NotebookRead`), a
        command that is only watched, a call that reads no existing file, or a command line
        that cannot be parsed.
    """
    if call.kind is ToolKind.READ and call.read is not None and call.read.line_count is not None:
        return _read_tool(call.read, cwd)
    if call.kind is not ToolKind.COMMAND or call.command is None or call.command.watch:
        return []
    command = call.command.line
    if not command.strip():
        return []
    try:
        argvs = parse_command(command, cwd).argvs
    except UnicodeEncodeError, ValueError:
        return []
    found: list[ReadRange] = []
    here = cwd
    feeds = False
    for argv in argvs:
        if not argv:
            continue
        name = Path(argv[0]).name
        if name in ("cd", "pushd"):
            here = _changed_directory(here, argv[1:], cwd)
            feeds = False
            continue
        found, feeds = _with_command(found, feeds, name, argv[1:], here)
    unique = list(dict.fromkeys(found))
    return unique[:MAX_READS]


def _read_tool(read: FileRead, cwd: Path) -> list[ReadRange]:
    """Give the reads of a line-oriented file read tool call.

    Args:
        read: Decoded `FileRead` payload.
        cwd: The directory relative paths resolve against.

    Returns:
        One read per existing file in `read.paths`, capped at `MAX_READS`.
    """
    found: list[ReadRange] = []
    start = read.first_line if read.first_line >= 1 else 1
    end = start + read.line_count - 1 if read.line_count is not None else None
    for raw in read.paths:
        path = _existing_file(raw, cwd)
        if path is not None:
            found.append(ReadRange(path, start, end))
    return found[:MAX_READS]


def _changed_directory(here: Path, arguments: Sequence[str], start: Path) -> Path:
    """Follow a `cd` or `pushd`.

    Args:
        here: The directory before it.
        arguments: Its arguments.
        start: The directory the command line started in, used when neither the
            target nor `here` is an existing directory.

    Returns:
        The new directory; `here` without a target (`cd`, `cd -`) or when the target is
        not an existing directory (a variable); `start` if `here` does not exist either.
    """
    targets = [word for word in arguments if not word.startswith("-")]
    if not targets:
        return here
    target = here / asuser.expanduser(targets[0])
    return target.resolve() if target.is_dir() else here if here.is_dir() else start


def _with_command(
    found: list[ReadRange], feeds: bool, name: str, arguments: Sequence[str], here: Path
) -> tuple[list[ReadRange], bool]:
    """Add the reads of one simple command.

    A command of the table without a file of its own narrows the last read if the command
    directly before it printed that read (`cat F | head -n 5`).

    Args:
        found: The reads of the commands before it.
        feeds: Whether the command directly before it printed the last read of `found`.
        name: The program's name, without its directory.
        arguments: Its arguments.
        here: The directory it runs in.

    Returns:
        The reads with this command's, and whether this command printed the last of them.
    """
    if name == "sed":
        lines, words = _sed(arguments)
    elif name == "head":
        lines, words = _head(arguments)
    elif name == "tail":
        lines, words = _tail(arguments)
    elif name in ("awk", "gawk", "mawk"):
        lines, words = _awk(arguments)
    elif name in WHOLE_FILE:
        lines, words = _whole(name, arguments)
    else:
        return found, False
    if lines is None:
        return found, False
    files = [path for word in words if (path := _existing_file(word, here)) is not None]
    if not files:
        if feeds and words == []:
            return [*found[:-1], _narrowed(found[-1], lines)], True
        return found, False
    return found + [_placed(path, lines) for path in files], True


@dataclass(frozen=True)
class Printed:
    """What a command prints of its input: lines `first` to `last`, or its last `tail`."""

    first: int = 1
    """First line printed, 1-based."""
    last: int | None = None
    """Last line printed, inclusive; None for the end."""
    tail: int = 0
    """If above 0: only the last `tail` lines are printed, and `first` and `last` do not
    count."""


def _placed(path: Path, lines: Printed) -> ReadRange:
    """Make the read of a file from what a command prints of it.

    Args:
        path: The file.
        lines: What the command prints.

    Returns:
        The read; for the last N lines the file's lines are counted.
    """
    if lines.tail:
        total = _line_count(path)
        if total is None:
            return ReadRange(path)
        return ReadRange(path, max(1, total - lines.tail + 1), max(total, 1))
    return ReadRange(path, lines.first, lines.last)


def _narrowed(read: ReadRange, lines: Printed) -> ReadRange:
    """Narrow an earlier read by a command that reads what that one printed.

    Args:
        read: The earlier read.
        lines: What the later command prints of its input.

    Returns:
        The lines of the file the later command shows. For the last N lines the file's lines
        are counted; if that fails and the earlier read has no last line, that read unchanged.
    """
    if lines.tail:
        ends = [end for end in (_line_count(read.path), read.end_line) if end is not None]
        if not ends:
            return read
        end = max(min(ends), read.start_line)
        return ReadRange(read.path, max(read.start_line, end - lines.tail + 1), end)
    start = read.start_line + lines.first - 1
    end = None if lines.last is None else read.start_line + lines.last - 1
    if read.end_line is not None:
        end = read.end_line if end is None else min(end, read.end_line)
    return ReadRange(read.path, start, end)


def _existing_file(word: str, here: Path) -> Path | None:
    """Resolve a word to an existing file.

    Args:
        word: An argument.
        here: The directory it is relative to.

    Returns:
        The file, absolute and resolved; None for an option, `-` or no existing file.
    """
    if not word or word.startswith("-"):
        return None
    try:
        path = here / asuser.expanduser(word)
        return path.resolve() if path.is_file() else None
    except OSError, RuntimeError, ValueError:
        return None


def _line_count(path: Path) -> int | None:
    """Count a file's lines.

    Args:
        path: The file.

    Returns:
        The number of lines, a last line without newline included; None for a file larger
        than `TAIL_COUNT_LIMIT` or one that cannot be read.
    """
    try:
        if path.stat().st_size > TAIL_COUNT_LIMIT:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def _sed(arguments: Sequence[str]) -> tuple[Printed | None, list[str]]:
    """Read a `sed` command.

    Args:
        arguments: Its arguments.

    Returns:
        The first line range its script prints; without a line range the whole file, or
        None with `-n`; and its file arguments. With `-i` None and no files.
    """
    scripts: list[str] = []
    files: list[str] = []
    quiet = False
    words = list(arguments)
    index = 0
    while index < len(words):
        word = words[index]
        if word in ("-e", "--expression") and index + 1 < len(words):
            scripts.append(words[index + 1])
            index += 2
            continue
        if word.startswith("--expression="):
            scripts.append(word.split("=", 1)[1])
        elif word in ("-n", "--quiet", "--silent"):
            quiet = True
        elif word.startswith("-i") or word.startswith("--in-place"):
            return None, []
        elif word.startswith("-") and len(word) > 1:
            if "n" in word[1:] and not word.startswith("--"):
                quiet = True
            if "i" in word[1:] and not word.startswith("--"):
                return None, []
        elif not scripts:
            scripts.append(word)
        else:
            files.append(word)
        index += 1
    for script in scripts:
        for part in script.split(";"):
            match = _SED_RANGE.match(part)
            if match:
                start = int(match.group(1))
                end = match.group(2)
                if end is None:
                    return Printed(start, start), files
                if end == "$":
                    return Printed(start), files
                if end.startswith("+"):
                    return Printed(start, start + int(end[1:])), files
                return Printed(start, max(start, int(end))), files
    return (Printed() if not quiet else None), files


def _head(arguments: Sequence[str]) -> tuple[Printed | None, list[str]]:
    """Read a `head` command.

    Args:
        arguments: Its arguments.

    Returns:
        Lines 1 to N (N = 10 without a count; the whole file for `-n -N` and `-c`); and
        its file arguments.
    """
    count, files, other = _count_and_files(arguments, "head")
    if other or (count is not None and count.startswith("-")):
        return Printed(), files
    number = 10 if count is None else int(count.lstrip("+"))
    return Printed(1, max(number, 1)), files


def _tail(arguments: Sequence[str]) -> tuple[Printed | None, list[str]]:
    """Read a `tail` command.

    Args:
        arguments: Its arguments.

    Returns:
        The last N lines (10 without a count), or from line A with `+A`; the whole file
        for `-c`; and its file arguments. `-f` follows the file, which changes nothing here.
    """
    count, files, other = _count_and_files(arguments, "tail")
    if other:
        return Printed(), files
    if count is None:
        return Printed(tail=10), files
    if count.startswith("+"):
        return Printed(max(int(count[1:]), 1)), files
    return Printed(tail=max(int(count.lstrip("-")), 1)), files


def _count_and_files(arguments: Sequence[str], name: str) -> tuple[str | None, list[str], bool]:
    """Split the arguments of `head` or `tail` into the line count and the files.

    Args:
        arguments: The arguments.
        name: "head" or "tail".

    Returns:
        The count as written (`"20"`, `"+5"`, `"-3"`) or None; the file arguments; and
        whether `-c` (bytes) was given.
    """
    count: str | None = None
    files: list[str] = []
    other = False
    words = list(arguments)
    index = 0
    while index < len(words):
        word = words[index]
        if word in ("-n", "--lines") and index + 1 < len(words):
            count = words[index + 1]
            index += 2
            continue
        if word.startswith("--lines="):
            count = word.split("=", 1)[1]
        elif word.startswith("-n") and len(word) > 2:
            count = word[2:]
        elif word in ("-c", "--bytes") or word.startswith(("-c", "--bytes")):
            other = True
            if word in ("-c", "--bytes"):
                index += 1
        elif _COUNT.match(word) and word.startswith("-"):
            count = word[1:]
        elif name == "tail" and re.match(r"^\+\d+$", word):
            count = word
        elif not word.startswith("-") or word == "-":
            files.append(word)
        index += 1
    if count is not None and not re.match(r"^[+-]?\d+$", count):
        count = None
    return count, files, other


def _awk(arguments: Sequence[str]) -> tuple[Printed | None, list[str]]:
    """Read an `awk` command whose program selects lines by `NR`.

    Args:
        arguments: Its arguments.

    Returns:
        The lines of the first comparison in its program of the form `NR==A`, `NR>=A` or
        `NR>A`, optionally with `&& NR<=B` or `&& NR<B` (ignored after `NR==A`), or as the start
        of a range that ends with `,NR==B`; None without one; and its file arguments. The rest
        of the program is ignored. With `-f` None and no files.
    """
    words = list(arguments)
    program: str | None = None
    files: list[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        if word in ("-F", "-v", "-f") and index + 1 < len(words):
            if word == "-f":
                return None, []
            index += 2
            continue
        if word.startswith("-") and program is None:
            index += 1
            continue
        if program is None:
            program = word
        else:
            files.append(word)
        index += 1
    match = _AWK_RANGE.search(program or "")
    if match is None:
        return None, files
    relation, first, upper, last, range_end = match.groups()
    start = int(first) + (1 if relation == ">" else 0)
    if range_end is not None:
        # The range goes on to the end of the file if its end line has passed already, and it
        # starts again after its end while `NR>A` holds.
        end = int(range_end)
        return Printed(start, end if relation == "==" and end >= start else None), files
    if relation == "==":
        return Printed(start, start), files
    if last is None:
        return Printed(start), files
    end = int(last) - (1 if upper == "<" else 0)
    return Printed(start, max(start, end)), files


def _whole(name: str, arguments: Sequence[str]) -> tuple[Printed | None, list[str]]:
    """Read `cat`, `nl`, `less`, `more` or `bat`.

    Args:
        name: The program's name; only for `bat` and `batcat` does `-r` take a value.
        arguments: Its arguments.

    Returns:
        The whole file, or the range of `bat -r A:B` (`--line-range`); and its file
        arguments.
    """
    lines = Printed()
    files: list[str] = []
    words = list(arguments)
    index = 0
    while index < len(words):
        word = words[index]
        value: str | None = None
        ranged = name in ("bat", "batcat") and word in ("-r", "--line-range")
        if ranged and index + 1 < len(words):
            value = words[index + 1]
            index += 1
        elif word.startswith("--line-range="):
            value = word.split("=", 1)[1]
        elif not word.startswith("-"):
            files.append(word)
        if value is not None:
            match = _BAT_RANGE.match(value)
            if match and (match.group(1) or match.group(2)):
                start = int(match.group(1) or 1)
                lines = Printed(start, int(match.group(2)) if match.group(2) else None)
        index += 1
    return lines, files
