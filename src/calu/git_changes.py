"""The changes of a git repository as a person reviews them: commits and diffs of whole files.

    log(limit, skip)    ─►  the branch, whether something is uncommitted, the newest commits
    changed(None)       ─►  the uncommitted changes: a snapshot of the working tree against HEAD
    changed(commit)     ─►  one commit against its first parent
    file_diff(old, new) ─►  the diff of one pair of file contents, by their git object ids
    content(blob)       ─►  one file content

Uncommitted changes are read from a **snapshot**. The agent goes on editing while a person reads,
so a line number of a diff of the working files would soon name another line. The snapshot is a git
tree that `git add` and `git write-tree` make from the working files, with an index and an object
directory of its own in a temporary directory. The repository's own index, objects and files are not
written to. Files git ignores are left out.

A file's diff is made from its two contents by object id and not by path, and a content that git
calls binary only because of an attribute is compared as text. So no entry of a `.gitattributes`
file can hide a change, one diff has exactly one section, and a comment on a line later finds the
same two contents again.
"""

import os
import re
import shutil
import tempfile
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from calu.honesty import GitError, run_git

MAX_FILES = 300
"""The most files of one change that are listed."""

MAX_FILE_LINES = 1_500
"""The most lines of one file's diff in the answer that holds all files."""

MAX_LINES = 15_000
"""The most lines of all diffs in one answer. A file whose lines do not fit into what the files
before it left is listed without them."""

MAX_LINE_CHARS = 2_000
"""The most characters of a line that a diff shows."""

MAX_BLOB_BYTES = 2_000_000
"""The largest file content that `GitChanges.changed` compares, that is commented on, or that is put
into a snapshot when git does not track the file."""

MAX_UNTRACKED = 5_000
"""The most untracked files a snapshot takes in."""

CONTEXT_LINES = 3
"""Unchanged lines around a change."""

BINARY_PROBE = 8_000
"""How many bytes git looks at to tell a binary content by a NUL byte."""

NO_BLOB = re.compile(r"0+")
"""The object id git writes for the missing side of an added or deleted file."""

OBJECT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
"""A full git object id."""

HUNK = re.compile(rb"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
"""The head of a hunk with the first line number of each side."""

STATUS = {"A": "added", "D": "deleted", "R": "renamed", "T": "type", "M": "changed"}
"""git's status letter -> what the answer calls it."""

SUBMODULE = "160000"
"""The mode of a submodule, whose object id is a commit of another repository."""


@dataclass(frozen=True)
class Commit:
    """One commit of the log."""

    id: str
    subject: str
    author: str
    time: int
    """When it was committed, in seconds since 1970."""


@dataclass(frozen=True)
class Log:
    """The newest commits of the checked-out branch."""

    branch: str | None
    """The branch; None if HEAD names a commit."""
    uncommitted: int
    """How many files differ from HEAD or are untracked."""
    commits: tuple[Commit, ...]
    more: bool
    """Whether older commits follow."""


@dataclass(frozen=True)
class Hunk:
    """A run of lines of a diff."""

    old_start: int
    """The 1-based number of its first line in the old content."""
    new_start: int
    """The same for the new content."""
    lines: tuple[str, ...]
    """Each line with " ", "+" or "-" before it, without its line break."""


@dataclass(frozen=True)
class FileDiff:
    """The diff of one pair of contents."""

    hunks: tuple[Hunk, ...] = ()
    added: int = 0
    """Added lines, those that `cut` left out included."""
    removed: int = 0
    """Removed lines, counted in the same way."""
    binary: bool = False
    """There are no hunks because the file is binary. For an added or a deleted file: its content
    is binary by `_is_binary`. For a changed file: git reports the diff as binary, and
    `_is_binary` holds for one of the two contents. With an attribute such as `* diff` git
    compares binary contents as text; then this is False and there are hunks."""
    cut: bool = False
    """`hunks` lack lines at the end."""


@dataclass(frozen=True)
class ChangedFile:
    """One file of a change."""

    path: str
    """Its path after the change, relative to the repository's top level."""
    old_path: str | None
    """Its path before the change, if that is another one."""
    status: str
    """A value of `STATUS`."""
    old: str | None
    """The object id of the old content; None for an added file and for a submodule."""
    new: str | None
    """The object id of the new content; None for a deleted file, for a submodule and for an
    untracked file larger than `MAX_BLOB_BYTES`."""
    diff: FileDiff = field(default_factory=FileDiff)
    too_large: bool = False
    """A content is larger than `MAX_BLOB_BYTES`, so the file is listed without a diff."""


@dataclass(frozen=True)
class Changes:
    """All files of one commit, or of the uncommitted changes."""

    files: tuple[ChangedFile, ...]
    left_out: int = 0
    """How many files are not listed, because the change has too many."""


class GitChanges:
    """Reads the commits and changes of the repository a directory belongs to.

    One instance keeps the snapshots it took until `close`, so that their contents can still be
    read. Its methods start git programs and block; call them in a worker thread, one at a time.
    """

    def __init__(self, directory: Path) -> None:
        """Remember the directory. Nothing is read yet.

        Args:
            directory: A directory inside the repository's working tree.
        """
        self.directory = directory
        self._scratch: Path | None = None

    def close(self) -> None:
        """Delete the snapshots. The next `changed(None)` begins new ones."""
        if self._scratch is not None:
            shutil.rmtree(self._scratch, ignore_errors=True)
            self._scratch = None

    def top(self) -> Path:
        """Find the top level of the working tree.

        Returns:
            Its path.

        Raises:
            GitError: If the directory is in no working tree.
        """
        return Path(os.fsdecode(self._git(["rev-parse", "--show-toplevel"]).rstrip(b"\n")))

    def log(self, limit: int, skip: int = 0) -> Log:
        """List the newest commits of the checked-out branch.

        Args:
            limit: The most commits to return.
            skip: How many of the newest commits to leave out.

        Returns:
            The log; without commits for a branch that has none yet.

        Raises:
            GitError: If the directory is in no working tree or git fails.
        """
        top = self.top()
        branch = os.fsdecode(self._git(["symbolic-ref", "--short", "-q", "HEAD"], (0, 1))).strip()
        status = ["status", "--porcelain=v2", "-z", "--untracked-files=all", "--no-renames"]
        # Records that start with "# " are headers; `status.showStash` adds one.
        changed = [
            entry
            for entry in self._git(status, cwd=top).split(b"\0")
            if entry and not entry.startswith(b"# ")
        ]
        commits: list[Commit] = []
        if self._head() is not None:
            output = self._git(
                [
                    "log",
                    "-z",
                    # A signature check would start gpg.
                    "--no-show-signature",
                    "--format=%H%x00%ct%x00%an%x00%s",
                    f"--max-count={limit + 1}",
                    f"--skip={skip}",
                    "HEAD",
                    "--",
                ]
            )
            fields = output.decode(errors="replace").split("\0")
            for commit, time, author, subject in zip(*[iter(fields)] * 4, strict=False):
                commits.append(Commit(commit, subject, author, int(time)))
        return Log(branch or None, len(changed), tuple(commits[:limit]), len(commits) > limit)

    def changed(self, commit: str | None) -> Changes:
        """Read one change with the diffs of its files.

        Args:
            commit: A full commit id for what that commit changed against its first parent, or
                against nothing if it has no parent. None for the uncommitted changes.

        Returns:
            The files in git's order, then the untracked files larger than `MAX_BLOB_BYTES`; up to
            `MAX_FILES` in all. A diff is cut at `MAX_FILE_LINES`, and all of them together at
            `MAX_LINES`.

        Raises:
            GitError: If the commit does not exist, the directory is in no working tree, or git
                fails.
            ValueError: If `commit` is no full object id.
        """
        large: list[ChangedFile] = []
        if commit is None:
            before = self._head() or self._empty_tree()
            after, large = self._snapshot()
        else:
            if not OBJECT_ID.fullmatch(commit):
                raise ValueError(f"no full commit id: {commit[:80]!r}")
            after = commit
            parents = self._git(["rev-list", "--parents", "--max-count=1", commit, "--"]).split()
            before = parents[1].decode() if len(parents) > 1 else self._empty_tree()
        files = [*self._listed(before, after), *large]
        shown = self._with_diffs(files[:MAX_FILES])
        return Changes(tuple(shown), max(0, len(files) - MAX_FILES))

    def file_diff(self, old: str | None, new: str | None, max_lines: int = MAX_LINES) -> FileDiff:
        """Compare two contents of any size; `MAX_BLOB_BYTES` is not checked here.

        Args:
            old: The object id of the old content; None for an empty one.
            new: The same for the new content.
            max_lines: The most lines the hunks hold.

        Returns:
            The diff.

        Raises:
            GitError: If a content does not exist or git fails.
            ValueError: If an id is no full object id.
        """
        ids = [_object_id(blob) for blob in (old, new) if blob is not None]
        if len(ids) < 2:
            content = self._git(["cat-file", "blob", ids[0]]) if ids else b""
            return _whole(content, "-" if new is None else "+", max_lines)
        options = ["--no-color", "--no-ext-diff", "--no-textconv", f"--unified={CONTEXT_LINES}"]
        diff = _parse(self._git(["diff", *options, *ids, "--"]), max_lines)
        if diff.binary and not any(
            _is_binary(self._git(["cat-file", "blob", blob])) for blob in ids
        ):
            # An attribute for every path (`* -diff`) also applies to an object id.
            diff = _parse(self._git(["diff", "--text", *options, *ids, "--"]), max_lines)
        return diff

    def content(self, blob: str | None) -> str:
        """Read one content.

        Args:
            blob: Its object id; None for an empty one.

        Returns:
            The text; bytes that are no UTF-8 are replaced.

        Raises:
            GitError: If it does not exist, is no file content or is larger than
                `MAX_BLOB_BYTES`.
            ValueError: If the id is no full object id.
        """
        if blob is None:
            return ""
        if self._sizes([_object_id(blob)])[0] > MAX_BLOB_BYTES:
            raise GitError("the file is too large to comment on")
        return self._git(["cat-file", "blob", blob]).decode(errors="replace")

    def _head(self) -> str | None:
        """Read the commit that is checked out.

        Returns:
            Its id; None on a branch without a commit.

        Raises:
            GitError: If git fails.
        """
        found = self._git(["rev-parse", "--verify", "-q", "HEAD^{commit}"], (0, 1))
        return found.decode().strip() or None

    def _empty_tree(self) -> str:
        """Name the tree without files, which git knows without having it stored.

        Returns:
            Its object id in the repository's object format.

        Raises:
            GitError: If git fails.
        """
        return self._git(["hash-object", "-t", "tree", "--stdin"], stdin=b"").decode().strip()

    def _snapshot(self) -> tuple[str, list[ChangedFile]]:
        """Make a tree of the working files (module docstring).

        Side effects: writes the changed files' contents into the temporary directory, which the
        first call creates.

        Returns:
            The tree's object id, and an entry for each untracked file that is larger than
            `MAX_BLOB_BYTES` and therefore not in the tree.

        Raises:
            GitError: If git fails, the temporary directory cannot be written, or there are more
                than `MAX_UNTRACKED` untracked files.
        """
        top = self.top()
        listed = self._git(["ls-files", "--others", "--exclude-standard", "-z"], cwd=top)
        # A path that ends with "/" is a repository inside this one that git does not track.
        untracked = [path for path in listed.split(b"\0") if path and not path.endswith(b"/")]
        if len(untracked) > MAX_UNTRACKED:
            raise GitError(
                f"there are {len(untracked)} untracked files; ignore those that are no work"
            )
        large: list[ChangedFile] = []
        small: list[bytes] = []
        for path in untracked:
            try:
                size = (top / os.fsdecode(path)).lstat().st_size
            except OSError:
                continue
            if size > MAX_BLOB_BYTES:
                name = path.decode(errors="replace")
                large.append(ChangedFile(name, None, STATUS["A"], None, None, too_large=True))
            else:
                small.append(path)
        try:
            if self._scratch is None:
                self._scratch = Path(tempfile.mkdtemp(prefix="calu-review-"))
                (self._scratch / "objects").mkdir()
            index = self._scratch / "index"
            own = Path(os.fsdecode(self._git(["rev-parse", "--git-path", "index"]).rstrip(b"\n")))
            index.unlink(missing_ok=True)
            # The copy knows which files are unchanged, so git hashes only the others. It keeps
            # the time of the original: git reads a file again whose own time is not older than
            # the index, because a quick change of the same length shows in nothing else.
            if (self.directory / own).exists():
                shutil.copy2(self.directory / own, index)
        except OSError as exc:
            raise GitError(f"the working tree could not be copied: {exc}") from exc
        environment = {"GIT_INDEX_FILE": str(index)}
        self._git(["add", "--update"], cwd=top, environment=environment)
        self._git(
            ["update-index", "--add", "--remove", "-z", "--stdin"],
            cwd=top,
            stdin=b"".join(path + b"\0" for path in small),
            environment=environment,
        )
        tree = self._git(["write-tree"], cwd=top, environment=environment)
        return tree.decode().strip(), large

    def _listed(self, before: str, after: str) -> list[ChangedFile]:
        """List the files that differ between two commits or trees, without their diffs.

        Args:
            before: The object id of the old side.
            after: The object id of the new side.

        Returns:
            One entry per file; a renamed file is one entry.

        Raises:
            GitError: If git fails.
        """
        output = self._git(
            ["diff-tree", "-r", "-z", "--raw", "--no-abbrev", "--find-renames", before, after]
        )
        records = iter(output.split(b"\0"))
        files: list[ChangedFile] = []
        for record in records:
            if not record.startswith(b":"):
                continue
            old_mode, new_mode, old, new, status = record[1:].decode().split(" ")
            first = next(records).decode(errors="replace")
            path = next(records).decode(errors="replace") if status[0] in "RC" else first
            files.append(
                ChangedFile(
                    path=path,
                    old_path=first if path != first else None,
                    status=STATUS.get(status[0], STATUS["M"]),
                    old=None if NO_BLOB.fullmatch(old) or old_mode == SUBMODULE else old,
                    new=None if NO_BLOB.fullmatch(new) or new_mode == SUBMODULE else new,
                )
            )
        return files

    def _with_diffs(self, files: Sequence[ChangedFile]) -> list[ChangedFile]:
        """Add its diff to each file, several at a time.

        Args:
            files: The files.

        Returns:
            The files in the same order.

        Raises:
            GitError: If git fails.
        """
        blobs = [blob for file in files for blob in (file.old, file.new) if blob]
        sizes = dict(zip(blobs, self._sizes(blobs), strict=True))

        def compared(file: ChangedFile) -> ChangedFile:
            """Read one file's diff.

            Args:
                file: The file.

            Returns:
                The file with its diff, or marked as too large.
            """
            if file.too_large or max(sizes.get(b or "", 0) for b in (file.old, file.new)) > (
                MAX_BLOB_BYTES
            ):
                return _replaced(file, FileDiff(), too_large=True)
            if file.old == file.new:
                return file
            return _replaced(file, self.file_diff(file.old, file.new, MAX_FILE_LINES))

        with ThreadPoolExecutor(max_workers=8) as pool:
            compared_files = list(pool.map(compared, files))
        room = MAX_LINES
        result: list[ChangedFile] = []
        for file in compared_files:
            lines = sum(len(hunk.lines) for hunk in file.diff.hunks)
            if lines > room:
                bare = FileDiff((), file.diff.added, file.diff.removed, cut=True)
                file = _replaced(file, bare)
            else:
                room -= lines
            result.append(file)
        return result

    def _sizes(self, blobs: Sequence[str]) -> list[int]:
        """Ask git how large contents are.

        Args:
            blobs: Their object ids.

        Returns:
            The size of each in bytes.

        Raises:
            GitError: If one of them does not exist or is no file content.
        """
        if not blobs:
            return []
        asked = "".join(f"{blob}\n" for blob in blobs).encode()
        sizes: list[int] = []
        for line in self._git(["cat-file", "--batch-check"], stdin=asked).decode().splitlines():
            parts = line.split(" ")
            if len(parts) != 3 or parts[1] != "blob":
                raise GitError(f"no file content: {line[:100]}")
            sizes.append(int(parts[2]))
        return sizes

    def _git(
        self,
        arguments: Sequence[str],
        accept: tuple[int, ...] = (0,),
        *,
        cwd: Path | None = None,
        stdin: bytes | None = None,
        environment: dict[str, str] | None = None,
    ) -> bytes:
        """Run git so that it also finds the contents of the snapshots (`calu.honesty.run_git`).

        New objects go into the temporary directory once it exists, never into the repository.

        Args:
            arguments: The arguments after git's own options.
            accept: The exit codes that are no error.
            cwd: Where to run; None for the directory.
            stdin: What git reads on its standard input.
            environment: More variables for git.

        Returns:
            The standard output.

        Raises:
            GitError: If git is missing, too slow or exits with another code.
        """
        variables = dict(environment or {})
        if self._scratch is not None:
            own = run_git(self.directory, ["rev-parse", "--git-path", "objects"]).rstrip(b"\n")
            variables["GIT_OBJECT_DIRECTORY"] = str(self._scratch / "objects")
            variables["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(self.directory / os.fsdecode(own))
        return run_git(
            cwd or self.directory, arguments, accept=accept, stdin=stdin, environment=variables
        )


def _replaced(file: ChangedFile, diff: FileDiff, too_large: bool = False) -> ChangedFile:
    """Copy a file's entry with another diff.

    Args:
        file: The entry.
        diff: The diff.
        too_large: As `ChangedFile.too_large`.

    Returns:
        The copy.
    """
    return ChangedFile(file.path, file.old_path, file.status, file.old, file.new, diff, too_large)


def _object_id(text: str) -> str:
    """Check that a text from a client is an object id and no option or revision.

    Args:
        text: The text.

    Returns:
        The same text.

    Raises:
        ValueError: If it is no full object id.
    """
    if not OBJECT_ID.fullmatch(text):
        raise ValueError(f"no full object id: {text[:80]!r}")
    return text


def _is_binary(content: bytes) -> bool:
    """Tell whether a content is binary by git's own rule for a file without attributes.

    Args:
        content: The content.

    Returns:
        True if one of its first `BINARY_PROBE` bytes is a NUL byte.
    """
    return b"\0" in content[:BINARY_PROBE]


def _whole(content: bytes, sign: str, max_lines: int) -> FileDiff:
    """Make the diff of an added or a deleted file, in which every line changed.

    Args:
        content: The file's content.
        sign: "+" for an added file, "-" for a deleted one.
        max_lines: The most lines the hunk holds.

    Returns:
        The diff. A content with a NUL byte near its beginning is binary, as for git.
    """
    if _is_binary(content):
        return FileDiff(binary=True)
    lines = content.split(b"\n")
    if not lines[-1]:
        lines.pop()
    if not lines:
        return FileDiff()
    kept = tuple(
        sign + line.decode(errors="replace")[:MAX_LINE_CHARS] for line in lines[:max_lines]
    )
    is_new = sign == "+"
    return FileDiff(
        (Hunk(0 if is_new else 1, 1 if is_new else 0, kept),) if kept else (),
        added=len(lines) if is_new else 0,
        removed=0 if is_new else len(lines),
        cut=len(kept) < len(lines),
    )


def _parse(output: bytes, max_lines: int) -> FileDiff:
    """Read git's diff of two contents.

    Args:
        output: What `git diff` printed for two object ids: nothing, or one section.
        max_lines: The most lines the hunks hold.

    Returns:
        The diff. git's note about a missing line break at the end of a file is left out.
    """
    hunks: list[Hunk] = []
    lines: list[str] = []
    starts: tuple[int, int] | None = None
    kept = added = removed = 0
    binary = cut = False
    for raw in output.removesuffix(b"\n").split(b"\n"):
        if head := HUNK.match(raw):
            if starts:
                hunks.append(Hunk(*starts, tuple(lines)))
            starts, lines = (int(head[1]), int(head[2])), []
        elif starts is None:
            binary = binary or raw.startswith(b"Binary files ")
        elif not raw or raw[:1] in (b" ", b"+", b"-"):
            # With `diff.suppressBlankEmpty` git writes a blank context line without its space.
            raw = raw or b" "
            added += raw[:1] == b"+"
            removed += raw[:1] == b"-"
            if kept < max_lines:
                lines.append(raw.decode(errors="replace")[: MAX_LINE_CHARS + 1])
                kept += 1
            else:
                cut = True
    if starts:
        hunks.append(Hunk(*starts, tuple(lines)))
    return FileDiff(tuple(h for h in hunks if h.lines), added, removed, binary, cut)
