"""What a command actually wrote, measured with git snapshots (agent/records/PLAN.md D31).

`Edit`, `Write` and `NotebookEdit` reach the tool gate with their exact content, so calu knows
what they change before they run. A Bash command does not: `sed -i`, a formatter, a code
generator or a script can write anything, and the command checker only *describes* what it
expects to happen. This module closes that gap for the cases where a project wants it.

    before = await snapshots.take()      # right before the command runs
    ... the command runs ...
    after = await snapshots.take()
    change = await snapshots.changes(before, after)   # paths, sizes, a bounded patch
    await snapshots.revert(before, after)             # if a checker refuses the result

The snapshots are git trees in a git directory of **calu's own**, outside the project
(`$XDG_STATE_HOME/calu/snapshots/<session>`), used with `--work-tree <project>`:

- the user's own repository gets no unreachable objects, and its index and branches are untouched;
- it works for a project directory that is not a git repository at all;
- the pre-state and the revert source are out of the agent's reach (the directory belongs on the
  sandbox's `denyRead` list);
- in-tree `.gitignore` files are still honoured, so `node_modules` is not hashed, while
  `always_capture` force-captures the few paths that matter and `.gitignore` would hide
  (`.env` and the like).

Measured on 2026-11-09, the first snapshot of a 236-file tree took 107 ms, later ones 2 ms, and
the objects took 2.5 MB. Every file that is not ignored is hashed and stored, whatever its size.
The limits apply to the patch only: a binary file or one above `max_file_bytes` is reported by
path and size without its content, and `max_patch_bytes` bounds what a checker ever sees.

What this does not do: a content-identical rewrite is invisible (intended), and ownership and
extended attributes are not covered. Of a git repository inside the project (a submodule, a clone)
a snapshot holds only the commit it has checked out, so uncommitted writes in it are missing from
the write set. A window is sound only while one command runs. With
overlapping background commands or subagents, the write set is reported as "overlapping",
because it then holds the writes of more than one step. Attribution without content, for every
step and without this machinery, is D32 (`calu.clock`, `calu.checkers.tools.changed_files`).
"""

import logging
import os
import re
import time
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

import anyio
import anyio.to_thread

from calu import asuser, debuglog

log = logging.getLogger(__name__)

GIT_TIMEOUT_S = 120.0
"""Upper bound for one git call. A first snapshot of a large tree hashes every file, so this is
much larger than the 30 s of `calu.checkers.changeset`."""

BINARY_PROBE = 8_000
"""Bytes of a file that are read to tell whether its content is binary (git's own heuristic: a
NUL byte within the first 8000 bytes)."""

DIFF_OPTIONS = ("--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--text")
"""Options of the `git diff` that makes the patch for a checker. `--text` shows the content of a
file that a `.gitattributes` in the project declares binary (`payload.py -diff`): which files
are binary is decided by `_measure` and `SnapshotStore._measure_deleted`, not by a file the agent
can write. `--no-renames` keeps one entry per path, as `diff-tree` lists them."""

STATUS_NAMES = {"A": "added", "M": "changed", "D": "deleted", "R": "renamed", "T": "type changed"}
"""Letter of `git diff-tree --name-status` -> word for a human and for a checker prompt."""


def default_root() -> Path:
    """Return the directory calu keeps its snapshot repositories in.

    It is `$XDG_STATE_HOME/calu/snapshots` (or `~/.local/state/calu/snapshots`). It is calu's
    own state, outside every project and on the sandbox's read deny list, so that a command
    cannot read the pre-state of the project or the source of a revert.

    Returns:
        The directory; it is not created here (`SnapshotStore.prepare` does that).
    """
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "calu" / "snapshots"


class SnapshotError(Exception):
    """A git call of the snapshot store failed; the caller continues without a snapshot."""


@dataclass(frozen=True)
class Change:
    """One path that a command wrote.

    `status` is the word from `STATUS_NAMES`. `size` is the file's size after the command, and
    for a deleted file its size before the command. `binary` is True if that content has a NUL
    byte in its first `BINARY_PROBE` bytes, in which case no patch for this path is shown. The
    content of a deleted file above `SnapshotStore.max_file_bytes` is not read, so `binary` is
    False for it; its size alone keeps it out of the patch.
    """

    status: str
    path: str
    size: int = 0
    binary: bool = False

    def line(self) -> str:
        """Describe the change in one line.

        Returns:
            Status and path, then in parentheses the size if it is not 0 and "binary" if
            `binary` is set. So a large deleted file is not called binary, whatever it held.
        """
        parts = [f"{self.size} bytes"] if self.size else []
        if self.binary:
            parts.append("binary")
        detail = f" ({', '.join(parts)})" if parts else ""
        return f"{self.status}: {self.path}{detail}"


@dataclass(frozen=True)
class ChangeSet:
    """Everything a command wrote, between two snapshots.

    `patch` is the unified diff, cut to `max_patch_bytes` characters and without binary and
    oversized files; `cut` says whether something was left out of it. `overlapping` is True if
    another tool call ran inside the same window, so the paths cannot be attributed to one
    command.
    """

    changes: tuple[Change, ...] = ()
    patch: str = ""
    cut: bool = False
    overlapping: bool = False

    @property
    def paths(self) -> tuple[str, ...]:
        """The paths that were written.

        Returns:
            One path per change, in the order git reported them.
        """
        return tuple(change.path for change in self.changes)

    def summary(self) -> str:
        """Describe the write set in one line, for an event or a log.

        Returns:
            The number of paths and the first few of them, or "no files changed".
        """
        if not self.changes:
            return "no files changed"
        shown = ", ".join(change.line() for change in self.changes[:5])
        more = f" and {len(self.changes) - 5} more" if len(self.changes) > 5 else ""
        overlap = (
            " (overlapping calls: not attributable to one command)" if self.overlapping else ""
        )
        return f"{len(self.changes)} path(s): {shown}{more}{overlap}"

    def undeclared(self, declaration: str) -> tuple[str, ...]:
        """Return the written paths that a text does not mention (the honesty check of D31).

        The command checker is asked to name the files a command edits. Comparing that prose
        with the write set is a blunt instrument. A summary may name a directory, or a path in
        another spelling. So this is a signal to show a human and a checker, never a decision
        on its own.

        Args:
            declaration: What the checker said the step does (its step summary).

        Returns:
            The paths that do not occur in `declaration`, neither whole nor by file name.
        """
        text = declaration.lower()
        missing: list[str] = []
        for change in self.changes:
            path = change.path.lower()
            if path in text or Path(path).name in text:
                continue
            missing.append(change.path)
        return tuple(missing)


@dataclass
class SnapshotStore:
    """Takes git snapshots of a project directory, outside that directory (D31).

    `prepare` must run once before `take`. Every method reports a failure by raising
    `SnapshotError`. A caller treats that as "no snapshot" and goes on, because a missing write
    set must not stop a session.
    """

    workspace: Path
    root: Path
    """calu's own git directory for this session; created by `prepare`."""
    max_file_bytes: int = 1_000_000
    max_patch_bytes: int = 200_000
    always_capture: Sequence[str] = ()
    """Paths to capture even though a `.gitignore` covers them, e.g. `.env`."""
    exclude: Sequence[str] = ()
    """Directories, relative to the project directory, that no snapshot holds: calu's own
    output inside the project (the session traces, D232). It may be set again between two
    snapshots; `take` applies the current value."""
    _ready: bool = field(default=False, init=False)
    _taking: anyio.Lock = field(default_factory=anyio.Lock, init=False)
    """Held while a snapshot is taken: two commands that end at the same time must not write
    the repository's index at once (git refuses the second with `index.lock`)."""
    _excluded: tuple[str, ...] | None = field(default=None, init=False)
    """The value of `exclude` that the repository's exclude file holds; None before the first
    snapshot."""

    async def prepare(self) -> None:
        """Create the git directory and its configuration.

        Side effects: creates `root` (with its parents) and initializes a bare repository in it.
        Git runs as the user calu works for, so that user owns the repository.
        Safe to call twice.

        Raises:
            SnapshotError: If the directory cannot be created or git is not available.
        """
        try:
            await anyio.to_thread.run_sync(lambda: self.root.mkdir(parents=True, exist_ok=True))
        except OSError as exc:
            raise SnapshotError(f"cannot create {self.root}: {exc}") from exc
        if not (self.root / "HEAD").exists():
            await self._git(["init", "--bare", "--quiet", str(self.root)], in_root=False)
        self._ready = True

    async def take(self) -> str:
        """Snapshot the project directory and return the id of the resulting git tree.

        Side effects: writes git objects into `root` for everything that changed since the last
        snapshot. It rewrites `<root>/info/exclude` when `exclude` changed since the last
        snapshot, and removes the excluded directories from the snapshot's index
        (`git rm --cached`). Both go through `_write_excludes`. In-tree `.gitignore` files are
        honoured; `always_capture` is added regardless. Git reads the project directory with
        the access of the user calu works for, not with calu's own. Two snapshots of the same
        store are taken one after the other. Of a git repository inside the project only the
        checked-out commit is recorded, not its files.

        Returns:
            The tree id (a hexadecimal object name).

        Raises:
            SnapshotError: If `prepare` has not run or a git call failed, which includes a
                repository inside the project that has no commit yet.
        """
        if not self._ready:
            raise SnapshotError("prepare() has not run")
        async with self._taking:
            await self._write_excludes()
            await self._git(["add", "-A", "--", "."])
            for path in self.always_capture:
                # A path a `.gitignore` covers is only captured when it is named explicitly;
                # an absent path is not an error, so failures here are logged and ignored.
                try:
                    await self._git(["add", "-f", "--", path])
                except SnapshotError as exc:
                    log.debug("not capturing %s: %s", path, exc)
            return (await self._git(["write-tree"])).strip()

    async def _write_excludes(self) -> None:
        """Bring the repository's exclude file in line with `exclude`.

        The snapshot repository's own `info/exclude` names the directories as patterns
        anchored at the project root, so `git add -A` leaves them out like ignored files.
        A directory that an earlier snapshot holds is taken out of the index.

        Side effects: writes `<root>/info/exclude` when `exclude` changed since the last
        snapshot.

        Raises:
            SnapshotError: If the file cannot be written.
        """
        wanted = tuple(path.strip("/") for path in self.exclude if path.strip("/"))
        if wanted == self._excluded:
            return
        lines = ["/" + re.sub(r"([\\*?\[\]!# ])", r"\\\1", path) + "/" for path in wanted]

        def write() -> None:
            """Write the exclude file."""
            info = self.root / "info"
            info.mkdir(exist_ok=True)
            (info / "exclude").write_text("".join(f"{line}\n" for line in lines))

        try:
            await anyio.to_thread.run_sync(write)
        except OSError as exc:
            raise SnapshotError(f"cannot write the exclude file of {self.root}: {exc}") from exc
        for path in wanted:
            await self._git(
                ["rm", "-r", "-f", "--cached", "--quiet", "--ignore-unmatch", "--", path]
            )
        self._excluded = wanted

    async def changes(
        self, before: str, after: str, skip: Collection[str] = (), prefix: str = ""
    ) -> ChangeSet:
        """Return what changed between two snapshots.

        Args:
            before: Tree id from `take` before the command ran.
            after: Tree id from `take` after it ran.
            skip: Paths, written as the result names them (with `prefix`), that are left out
                of the write set and of its patch: files somebody else is known to have
                written between the two snapshots (the user through an editor,
                `WriteSets.user_edited`).
            prefix: Put before every path of the result and of the patch's file names, e.g.
                ".claude/worktrees/wta/" for the snapshots of a worktree (D251), so that the
                paths are relative to the session directory; "" for the session directory
                itself.

        Returns:
            The write set: one `Change` per path, and a patch cut to `max_patch_bytes`
            (counted in characters of the decoded text) that leaves out binary files and files
            above `max_file_bytes`; a deleted file counts with the content it had before. Unless
            `cut` is True, the patch holds the diff of every path. File names are passed to git
            as literal paths, and a `.gitattributes` entry cannot hide content (`DIFF_OPTIONS`).

        Raises:
            SnapshotError: If a git call failed, or if git left a path out of the patch that it
                was asked for. The caller must then treat the write set as not measured.
        """
        if before == after:
            return ChangeSet()
        listed = await self._git(["diff-tree", "-r", "--name-status", "-z", before, after])
        left_out = tuple(path.strip("/") for path in self.exclude if path.strip("/"))
        changes = [
            change
            for change in await self._parse(listed, before)
            # A directory that was excluded after a snapshot held it would show as deleted.
            if not any(change.path == p or change.path.startswith(p + "/") for p in left_out)
            and prefix + change.path not in skip
        ]
        if not changes:
            return ChangeSet()
        small = [
            change.path
            for change in changes
            if not change.binary and change.size <= self.max_file_bytes
        ]
        patch, cut = "", len(small) != len(changes)
        if small:
            named = [f"--src-prefix=a/{prefix}", f"--dst-prefix=b/{prefix}"] if prefix else []
            patch = await self._git(["diff", *DIFF_OPTIONS, *named, before, after, "--", *small])
            # The patch is what a checker judges, so it must hold every path it was asked for.
            # Asking git for the names with the same arguments shows what it really selected.
            names = await self._git(
                ["diff", *DIFF_OPTIONS, "--name-only", "-z", before, after, "--", *small]
            )
            missing = sorted(set(small) - {name for name in names.split("\0") if name})
            if missing:
                raise SnapshotError(
                    f"the patch leaves out {len(missing)} changed path(s): "
                    + ", ".join(missing[:5])
                )
            if len(patch) > self.max_patch_bytes:
                patch, cut = patch[: self.max_patch_bytes] + "\n[... the diff was cut]\n", True
        if prefix:
            changes = [replace(change, path=prefix + change.path) for change in changes]
        return ChangeSet(changes=tuple(changes), patch=patch, cut=cut)

    async def revert(self, before: str, after: str, paths: Sequence[str] = ()) -> bool:
        """Undo the change between two snapshots in the working tree.

        Both trees stay in `root` until that directory is deleted (`WriteSets.discard`, when
        the run ends). Until then the reverted state can be read back with
        `git show <after>:<path>` if the revert turns out to be wrong.

        Side effect: changes files in the project directory, as the user calu works for (git
        apply runs as that user).

        Args:
            before: Tree id of the state to go back to.
            after: Tree id of the current state.
            paths: Which paths to revert; empty reverts all of them. They are literal file
                names: git's pathspec magic (`:!name`, `:(glob)...`) is switched off.

        Returns:
            True if the revert applied or there was nothing to revert. False if `git apply`
            failed. Usually the working tree has moved on since the snapshot: git then refuses
            the patch as a whole and leaves the tree untouched. False also covers a missing git
            and a timeout of `git apply`, which can leave some files already reverted.

        Raises:
            SnapshotError: If the patch between the two trees could not be made: git is
                missing, timed out or refused the diff, e.g. for an unknown tree id.
        """
        arguments = ["diff", "--no-color", "--no-ext-diff", "--no-textconv", "--binary"]
        arguments += [before, after]
        if paths:
            arguments += ["--", *paths]
        # The patch stays bytes: a text file need not be UTF-8, and git must get back exactly
        # what the file held.
        patch = await self._git_bytes(arguments)
        if not patch.strip():
            return True
        try:
            await self._git_bytes(["apply", "--reverse", "--whitespace=nowarn", "-"], stdin=patch)
        except SnapshotError as exc:
            log.warning("the revert did not apply: %s", exc)
            return False
        return True

    async def _parse(self, listed: str, before: str) -> list[Change]:
        """Turn the output of `diff-tree --name-status -z` into changes with sizes.

        Args:
            listed: The NUL-separated output: a status field, then its path, and for a rename or
                a copy the old path and then the new one.
            before: Tree id of the snapshot before the command; it holds the deleted files.

        Returns:
            One `Change` per path, with the size of the file as it is now (of a deleted file:
            as it was in `before`) and whether that content is binary.

        Raises:
            SnapshotError: If git could not read the deleted files.
        """
        fields = [part for part in listed.split("\0") if part]
        pairs: list[tuple[str, str]] = []
        index = 0
        while index < len(fields):
            status = fields[index][:1]
            index += 1
            step = 2 if status in ("R", "C") else 1  # a rename names the old path first
            if index + step - 1 >= len(fields):
                break
            pairs.append((status, fields[index + step - 1]))
            index += step
        there = [path for status, path in pairs if status != "D"]
        on_disk = await anyio.to_thread.run_sync(lambda: _measure(self.workspace, there))
        measured = dict(zip(there, on_disk, strict=True))
        measured |= await self._measure_deleted(
            before, [path for status, path in pairs if status == "D"]
        )
        return [
            Change(STATUS_NAMES.get(status, status), path, *measured[path])
            for status, path in pairs
        ]

    async def _measure_deleted(
        self, before: str, paths: Sequence[str]
    ) -> dict[str, tuple[int, bool]]:
        """Read the size of deleted files and whether their content was binary.

        The content of a file above `max_file_bytes` is not read. Such a file is left out of
        the patch for its size alone.

        Args:
            before: Tree id of the snapshot that still holds the files.
            paths: The deleted paths.

        Returns:
            Path -> (size, binary), for each of `paths`. It is (0, False) for an entry without
            content of its own (a nested repository), and `binary` is False for a file above
            `max_file_bytes`.

        Raises:
            SnapshotError: If a git call failed.
        """
        measured: dict[str, tuple[int, bool]] = {path: (0, False) for path in paths}
        if not paths:
            return measured
        listed = await self._git(["ls-tree", "-r", "-l", "-z", before, "--", *paths])
        probed: list[tuple[str, str, int]] = []
        for entry in filter(None, listed.split("\0")):
            about, _, path = entry.partition("\t")
            _mode, kind, name, size = about.split()
            if kind != "blob" or path not in measured:
                continue
            measured[path] = (int(size), False)
            if int(size) <= self.max_file_bytes:
                probed.append((path, name, int(size)))
        if not probed:
            return measured
        names = "".join(f"{name}\n" for _path, name, _size in probed)
        contents = await self._git_bytes(["cat-file", "--batch"], stdin=names.encode())
        start = 0
        for path, _name, size in probed:
            # Each object is a header line, its content and a newline.
            start = contents.index(b"\n", start) + 1
            binary = b"\0" in contents[start : start + min(size, BINARY_PROBE)]
            measured[path] = (size, binary)
            start += size + 1
        return measured

    async def _git(self, arguments: list[str], *, in_root: bool = True) -> str:
        """Run one git command, as `_git_bytes` does, and return its output as text.

        Args:
            arguments: The git arguments, e.g. `["write-tree"]`.
            in_root: As for `_git_bytes`.

        Returns:
            The standard output; bytes that are not UTF-8 are replaced by U+FFFD.

        Raises:
            SnapshotError: If git is missing, timed out or exited with an error.
        """
        done = await self._git_bytes(arguments, in_root=in_root)
        return done.decode(errors="replace")

    async def _git_bytes(
        self, arguments: list[str], *, in_root: bool = True, stdin: bytes = b""
    ) -> bytes:
        """Run one git command against the snapshot repository.

        Git reads neither the user's nor the system's configuration, and every path argument
        is a literal file name (`GIT_LITERAL_PATHSPECS`). The process runs as the user that
        calu works for (`asuser.child`). At level DEBUG the current debug log names a command
        that succeeded, with its duration (`calu.debuglog`).

        Args:
            arguments: The git arguments, e.g. `["write-tree"]`.
            in_root: Whether to point git at the snapshot directory and the work tree (False for
                `init`, which takes the path itself).
            stdin: What to write to the command's standard input.

        Returns:
            The standard output, unchanged.

        Raises:
            SnapshotError: If git is missing, timed out or exited with an error.
        """
        command = ["git"]
        if in_root:
            command += [
                f"--git-dir={self.root}",
                f"--work-tree={self.workspace}",
                "-c",
                "core.bare=false",
                "-c",
                "gc.auto=0",
                "-c",
                "core.untrackedCache=true",
            ]
        command += arguments
        started = time.monotonic()
        try:
            with anyio.fail_after(GIT_TIMEOUT_S):
                done = await anyio.run_process(
                    command,
                    cwd=self.workspace,
                    check=False,
                    input=stdin or None,
                    **asuser.child(
                        {
                            **os.environ,
                            "GIT_CONFIG_GLOBAL": "/dev/null",
                            "GIT_CONFIG_SYSTEM": "/dev/null",
                            # File names come from the project, which the agent writes: a
                            # file called `:!other.py` must name itself and not "everything
                            # but other.py" (pathspec magic also applies after `--`).
                            "GIT_LITERAL_PATHSPECS": "1",
                        }
                    ),
                )
        except (OSError, TimeoutError) as exc:
            raise SnapshotError(f"git {arguments[0]} failed: {exc}") from exc
        if done.returncode != 0:
            message = done.stderr.decode(errors="replace").strip().splitlines()
            raise SnapshotError(
                message[0] if message else f"git {arguments[0]} exited {done.returncode}"
            )
        debuglog.current().debug(
            f"program: git {debuglog.cut(' '.join(arguments))} (snapshot of {self.workspace}): "
            f"exit code {done.returncode}",
            time.monotonic() - started,
        )
        return done.stdout


def _measure(workspace: Path, paths: Sequence[str]) -> list[tuple[int, bool]]:
    """Read the size of each changed file and whether its content is binary.

    The binary test is git's own: a NUL byte within the first `BINARY_PROBE` bytes. Reading only
    that much keeps the test cheap for large files, where it matters most.

    Runs synchronously in a worker thread, because it stats and reads files.

    Args:
        workspace: The project directory.
        paths: The changed files that were not deleted, relative to `workspace`.

    Returns:
        One (size, binary) pair per path, in the same order. A path that cannot be read (a
        file that is gone by now, for example) is reported as (0, False).
    """
    measured: list[tuple[int, bool]] = []
    for path in paths:
        absolute = workspace / path
        try:
            if not absolute.is_file():
                measured.append((0, False))
                continue
            size = absolute.stat().st_size
            with absolute.open("rb") as handle:
                binary = b"\0" in handle.read(BINARY_PROBE)
        except OSError:
            measured.append((0, False))
            continue
        measured.append((size, binary))
    return measured
