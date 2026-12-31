r"""Which files a search tool reads when it is pointed at a directory (agent/records/PLAN.md D146).

A `Read` of `.env` names the file, so the read deny list sees it. A `Grep` of the project
directory names only the directory. Claude Code's Grep reads every file below it, hidden files
included and git-ignored files excluded (measured with CLI 2.1.294,
`45923e43:agent/records/notes/spike-results.md` D146).
So a protected file that is not git-ignored was read with no check at all. This module lists
the files such a search reads, the way Claude Code does, so that the rules can apply the read
deny list to each of them.

    Grep(path=D, glob=G)
        D in a git work tree, not ignored by git
                              ->  git ls-files --cached --others --exclude-standard  (under D)
        otherwise             ->  every file below D, hidden ones included, except `.git`
        then                  ->  keep the files that G matches (all of them without G)

The listing errs towards too many files. A file listed that the search would skip only makes the
step ask; a file missed would be read unchecked. Three rare globs can miss files: one with an
escaped brace (`\{`), because its braces are expanded all the same, one that names `..`, and one
with "/" for a search that runs above the project (`searched_files`, `root`).
"""

import fnmatch
import os
import re
import stat
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from calu import asuser

LIMIT = 200_000
"""Most files listed for one search; a larger tree is reported as incomplete."""

TIME_LIMIT_S = 3.0
"""Longest a listing may take; a slower tree (a Windows drive under WSL, `/`) is reported as
incomplete, which sends the step to the checker instead of stalling it (D168)."""

READ_ENTRIES = ("--cached", "--others")
"""Options of `git ls-files`: the tracked and the untracked, not ignored files."""

IGNORED_ENTRIES = ("--others", "--ignored", "--directory")
"""Options of `git ls-files`: the ignored files; an ignored directory is one entry that ends in
"/", and git does not look into it."""

MAX_ALTERNATIVES = 200
"""Most alternatives the braces of one glob are expanded to; a glob with more matches every
file, because each further group multiplies their number."""


@dataclass
class SearchedFiles:
    """The files a directory search reads, as far as they could be listed."""

    files: list[str] = field(default_factory=list)
    """Their absolute paths, as text: a `Path` per file took a third of the time of a check."""
    complete: bool = True
    """False when the listing stopped at `LIMIT` or `TIME_LIMIT_S`."""


def searched_files(
    directory: Path,
    globs: Sequence[str] = (),
    *,
    git_ignore: bool = True,
    hidden: bool = True,
    ignore_case: bool = False,
    named_ignored: bool = False,
    root: Path | None = None,
) -> SearchedFiles:
    """List the files a search of `directory` reads.

    The defaults describe Claude Code's Grep tool. `grep -r` reads git-ignored files too
    (`git_ignore=False`); `rg` and `ag` skip hidden ones unless told otherwise
    (`hidden=False`), D149.

    Side effects: when `git_ignore` is True, runs `git check-ignore` in the parent of
    `directory` and `git ls-files` in `directory`. Each git call is bounded by what is left of
    the listing's time limit (`TIME_LIMIT_S`). Otherwise, outside a git work tree, when git
    ignores `directory` itself, or when git fails, it walks the directory without following
    symbolic links. So the files of an ignored `directory` are listed even with `git_ignore`.

    Args:
        directory: An absolute directory. A file lists itself, whatever the other arguments
            say: `rg x .env` reads it. Any other path lists nothing.
        globs: The search's file filters; a file has to match one. Each is a pattern for the
            base name, or for the path if it contains "/". rg takes such a path relative to its
            working directory, which is not known here, so it may start at `directory` or at
            any directory above it, up to `root` (`_below`). Braces are expanded
            (`*.{ts,tsx}`), more than `MAX_ALTERNATIVES` of them to every file. A negated one
            ("!...") only takes files away and is not applied.
        git_ignore: Whether the search leaves out what git ignores.
        hidden: Whether the search reads files whose path has a part starting with ".".
        ignore_case: Whether the filters match without regard to case.
        named_ignored: With `git_ignore`, whether an ignored file is read all the same when a
            filter names it, as rg does (measured with rg 14.1): `rg -g '.e*'` reads an ignored
            `.env`. It enters an ignored directory only if a filter names the directory, so
            `rg -g '*.py'` leaves `.venv` alone and `rg -g '*'` does not.
        root: The highest directory a glob with "/" may start at, usually the project. Without
            it, or if `directory` is not in it, that is the root of the file system.

    Returns:
        The files, absolute, and whether the listing is complete.
    """
    if directory.is_file():
        return SearchedFiles([str(directory)])
    if not directory.is_dir():
        return SearchedFiles()
    found = SearchedFiles()
    deadline = time.monotonic() + TIME_LIMIT_S
    patterns = [p for glob in globs if not glob.startswith("!") for p in expand_braces(glob)]
    inside = root is not None and directory.is_relative_to(root)
    folders = directory.relative_to(root).parts if root and inside else directory.parts[1:]
    if ignore_case:
        patterns = [p.lower() for p in patterns]
        folders = tuple(name.lower() for name in folders)
    patterns = [rest for p in patterns for rest in _below(_without_escapes(p), folders)]

    def named(rel: str) -> bool:
        """Tell whether a filter names a path.

        Args:
            rel: The path, relative to `directory`.

        Returns:
            True if one matches.
        """
        return any(_glob_matches(p, rel.lower() if ignore_case else rel) for p in patterns)

    relative, complete = _listing(directory, git_ignore, deadline)
    if git_ignore and named_ignored:
        for entry in _git_files(directory, deadline, IGNORED_ENTRIES) or ():
            if not entry.endswith("/"):
                relative.append(entry)
            elif named(entry.rstrip("/")):
                inner, whole = _walk(directory / entry, deadline)
                relative += [entry + name for name in inner]
                complete = complete and whole
    found.complete = complete and len(relative) <= LIMIT
    top = os.path.join(directory, "")
    for rel in relative[:LIMIT]:
        if patterns and not named(rel):
            continue
        if not hidden and any(part.startswith(".") for part in Path(rel).parts):
            continue
        found.files.append(top + rel)
    return found


def _listing(
    directory: Path, git_ignore: bool, deadline: float, seen: frozenset[Path] = frozenset()
) -> tuple[list[str], bool]:
    """List the files below `directory` that a search reads, as relative paths (D146, D168).

    With `git_ignore`, git's own list is used. An ignored directory, or one git cannot list,
    is walked instead. The reason is that a search given an ignored directory explicitly still
    reads it (measured with rg: `rg x secrets` reads `secrets/prod.key`). An entry of git's
    list that is itself a directory -- an untracked nested repository (`nested/`) or a
    submodule's gitlink -- is listed in its own right, because rg descends into it.

    Args:
        directory: The directory.
        git_ignore: Whether the search leaves out what git ignores.
        deadline: `time.monotonic()` value after which the listing stops, incomplete.
        seen: Directories already being listed further up, so that an entry naming one of them
            -- the `./` git lists inside an uninitialised submodule -- is not listed again
            (it recursed until RecursionError, D172).

    Returns:
        (paths relative to `directory`, whether the listing is complete).
    """
    here = directory.resolve()
    seen = seen | {here}
    listed = (
        _git_files(directory, deadline)
        if git_ignore and not _ignored(directory, deadline)
        else None
    )
    if listed is None:
        return _walk(directory, deadline)
    relative: list[str] = []
    top = os.path.join(directory, "")
    for entry in listed:
        if time.monotonic() > deadline or len(relative) > LIMIT:
            return relative, False
        if not entry.endswith("/"):
            try:
                mode = os.lstat(top + entry).st_mode
            except OSError:
                mode = stat.S_IFREG  # deleted, or not to be read: listed as git names it
            if not (stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
                # Nearly every entry. What follows is for nested repositories and links.
                relative.append(entry)
                continue
        path = directory / entry.rstrip("/")
        resolved = path.resolve()
        if resolved == here:
            # `./`: git lists an uninitialised submodule as itself, but rg still reads the
            # untracked files in it -- walk it rather than skip it (D173; skipping let a Grep
            # read `sub/.env` unchecked).
            inner, complete = _walk(directory, deadline)
            relative += inner
            if not complete:
                return relative, False
            continue
        if resolved in seen:
            continue  # a link back to a directory above: nothing new below it
        if entry.endswith("/") or (path.is_dir() and not path.is_symlink()):
            inner, complete = _listing(path, git_ignore, deadline, seen)
            relative += [f"{entry.rstrip('/')}/{name}" for name in inner]
            if not complete:
                return relative, False
        else:
            relative.append(entry)
    return relative, True


def _walk(directory: Path, deadline: float) -> tuple[list[str], bool]:
    """List every file below `directory`, hidden ones included, without following links.

    The `.git` directory is left out: the files in it are not part of what a search of the
    work tree reads. Other hidden directories are walked.

    Args:
        directory: The directory.
        deadline: `time.monotonic()` value after which the walk stops, incomplete.

    Returns:
        (paths relative to `directory`, whether the walk finished).
    """
    relative: list[str] = []
    top = os.path.join(directory, "")
    for root, dirs, names in os.walk(top):
        dirs[:] = [d for d in dirs if d != ".git"]
        # Texts, not `Path`: a tree with a virtual environment has tens of thousands of files.
        base = os.path.join(root, "")[len(top) :]
        relative += [base + name for name in names]
        if len(relative) > LIMIT or time.monotonic() > deadline:
            return relative, False
    return relative, True


def _ignored(directory: Path, deadline: float) -> bool:
    """Tell whether git ignores `directory` itself.

    Args:
        directory: The directory.
        deadline: `time.monotonic()` value the git call may not run past.

    Returns:
        True if `git check-ignore` says so; False otherwise, also outside a work tree.
    """
    try:
        done = subprocess.run(
            ["git", "check-ignore", "-q", directory.name],
            cwd=directory.parent,
            capture_output=True,
            timeout=_remaining(deadline),
            check=False,
            **asuser.child(),
        )
    except OSError, subprocess.TimeoutExpired:
        return False
    return done.returncode == 0


def _remaining(deadline: float) -> float:
    """Return the seconds left until `deadline`, at least a little and at most 5.

    Args:
        deadline: A `time.monotonic()` value.

    Returns:
        The timeout for one git call, so that git cannot outlast the listing's time limit.
    """
    return min(5.0, max(0.05, deadline - time.monotonic()))


def _git_files(
    directory: Path, deadline: float | None = None, which: Sequence[str] = READ_ENTRIES
) -> list[str] | None:
    """Ask git for files below `directory`.

    Args:
        directory: The directory.
        deadline: `time.monotonic()` value the git call may not run past; None allows 5 s.
        which: The options of `git ls-files`: `READ_ENTRIES` or `IGNORED_ENTRIES`.

    Returns:
        Paths relative to `directory`, or None if it is not in a git work tree or git fails.
    """
    try:
        done = subprocess.run(
            ["git", "ls-files", "-z", "--exclude-standard", *which],
            cwd=directory,
            capture_output=True,
            timeout=_remaining(deadline) if deadline is not None else 5,
            check=False,
            **asuser.child(),
        )
    except OSError, subprocess.TimeoutExpired:
        return None
    if done.returncode != 0:
        return None
    return [name for name in done.stdout.decode("utf-8", "replace").split("\0") if name]


def expand_braces(glob: str) -> list[str]:
    """Expand every `{a,b}` in a glob, also several groups and nested ones.

    Args:
        glob: The glob, e.g. "*.{ts,tsx}".

    Returns:
        The distinct alternatives, e.g. ["*.ts", "*.tsx"]; the glob itself if it has no
        braces, and ["*"] if there are more than `MAX_ALTERNATIVES`.
    """
    forms = [glob]
    while True:
        expanded: list[str] = []
        for form in forms:
            # The innermost group first: it holds no other group, so its commas are its own.
            match = re.search(r"\{([^{}]*)\}", form)
            if match is None:
                expanded.append(form)
                continue
            head, tail = form[: match.start()], form[match.end() :]
            expanded += [head + option + tail for option in match.group(1).split(",")]
        expanded = list(dict.fromkeys(expanded))
        if len(expanded) > MAX_ALTERNATIVES:
            return ["*"]
        if expanded == forms:
            return forms
        forms = expanded


def _without_escapes(pattern: str) -> str:
    r"""Rewrite the backslash escapes of a glob, which `fnmatch` does not know.

    Args:
        pattern: One glob without braces, e.g. `\.env` or `a\*b`.

    Returns:
        The same glob for `fnmatch`: `.env`, `a[*]b`.
    """
    return re.sub(r"\\(.)", lambda m: f"[{m[1]}]" if m[1] in "*?[" else m[1], pattern)


def _below(pattern: str, folders: Sequence[str]) -> list[str]:
    """Rewrite a glob with "/" for the paths relative to the searched directory.

    Args:
        pattern: One glob without braces and escapes.
        folders: The names of the directories from the highest one the glob may start at
            down to the searched one, without the highest.

    Returns:
        A glob without "/" as it is. Otherwise what is left of the glob in the searched
        directory if it starts there or in a directory above, each with a leading "/":
        `src/*.py` gives `/src/*.py`, and in a directory `src` also `/*.py`.
    """
    if "/" not in pattern:
        return [pattern]
    whole = tuple(pattern.lstrip("/").split("/"))

    def reached(rests: set[tuple[str, ...]]) -> set[tuple[str, ...]]:
        """Add what is left when a leading `**` stands for no further directory.

        Args:
            rests: Path parts of the glob that are left.

        Returns:
            `rests` with these added.
        """
        found = set(rests)
        for rest in rests:
            while rest[0] == "**" and len(rest) > 1:
                rest = rest[1:]
                found.add(rest)
        return found

    active = reached({whole})
    for name in folders:
        entered = {
            rest if rest[0] == "**" else rest[1:]
            for rest in active
            if rest[0] == "**" or (len(rest) > 1 and fnmatch.fnmatchcase(name, rest[0]))
        }
        active = reached(entered | {whole})
    return sorted("/" + "/".join(rest) for rest in active)


def _glob_matches(pattern: str, relative: str) -> bool:
    """Match a file against one Grep glob, approximately as ripgrep does.

    Args:
        pattern: One glob without braces and escapes, as `_below` gives it.
        relative: The file's path relative to the searched directory.

    Returns:
        True if a glob without "/" matches the base name, or any glob matches the relative
        path (`**/` also matching no directory at all; a leading "/" is that directory).
    """
    if "/" not in pattern and fnmatch.fnmatch(os.path.basename(relative), pattern):
        return True
    pattern = pattern.removeprefix("/")
    return fnmatch.fnmatch(relative, pattern) or fnmatch.fnmatch(
        relative, pattern.replace("**/", "")
    )
