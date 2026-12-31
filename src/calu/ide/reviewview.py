"""Reviewing changes from a client without the files: the requests `ide.git.*` of `calu ide`.

A phone shows the commits and the uncommitted changes of the project the attached session works in,
and a comment on a line of a diff goes into that session's chat:

    client ── ide.git.log {limit, skip} ──────► ReviewView ──► calu.git_changes ──► git
           ── ide.git.diff {commit} ──────────►      │
           ── ide.git.file {old, new} ────────►      │
           ── ide.git.comment {…, line, text} ►      └──► comment.add ──► the attached session

`45923e43:agent/records/notes/android-review-design.md` has the shapes. A client names file contents
by their git object ids, as `ide.git.diff` gave them. So a comment quotes the lines the person saw,
also when the agent has edited the file since.
"""

import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import anyio
import anyio.to_thread

from calu.acp.peer import RpcError
from calu.git_changes import GitChanges
from calu.honesty import GitError
from calu.ide.access import INVALID_PARAMS

GIT_FAILED = -32040
"""git could not answer: no repository, an unknown commit, or a git command that failed."""

DEFAULT_COMMITS = 30
"""How many commits `ide.git.log` returns when the client names no number."""

MAX_COMMITS = 200
"""The most commits of one answer."""

LONE_CARRIAGE_RETURN = re.compile(r"\r(?!\n)")
"""A carriage return that ends a line for an editor, but not for git."""

Workspace = Callable[[], Path]
"""Names the directory of the attached session; raises `RpcError` if none is attached."""

Call = Callable[[str, dict[str, Any]], Awaitable[Any]]
"""Sends a request to the attached session: (method, params) -> its result."""


class ReviewView:
    """Answers `ide.git.*` for the directory of the attached session."""

    def __init__(self, workspace: Workspace, call: Call) -> None:
        """Remember how to reach the session. Nothing is read yet.

        Args:
            workspace: Names the attached session's directory.
            call: Sends that session a request.
        """
        self._workspace = workspace
        self._call = call
        self._changes: GitChanges | None = None
        self._lock = anyio.Lock()
        """One reading at a time: they share the snapshot's index."""
        self.handlers = {
            "ide.git.log": self._log,
            "ide.git.diff": self._diff,
            "ide.git.file": self._file,
            "ide.git.comment": self._comment,
        }

    async def close(self) -> None:
        """Delete the snapshots of the uncommitted changes."""
        async with self._lock:
            if self._changes is not None:
                await anyio.to_thread.run_sync(self._changes.close)
                self._changes = None

    async def _read[T](self, reading: Callable[[GitChanges], T]) -> T:
        """Read something from the repository of the attached session's directory.

        Side effect: the snapshots of another directory, read before, are deleted.

        Args:
            reading: What to read; it runs in a worker thread.

        Returns:
            What `reading` returned.

        Raises:
            RpcError: The error of `Workspace` if no session is attached; `GIT_FAILED` if git
                failed; `INVALID_PARAMS` if the client named no object id.
        """
        directory = self._workspace()
        async with self._lock:
            if self._changes is None or self._changes.directory != directory:
                if self._changes is not None:
                    await anyio.to_thread.run_sync(self._changes.close)
                self._changes = GitChanges(directory)
            changes = self._changes
            try:
                return await anyio.to_thread.run_sync(lambda: reading(changes))
            except GitError as error:
                raise RpcError(GIT_FAILED, str(error)) from error
            except ValueError as error:
                raise RpcError(INVALID_PARAMS, str(error)) from error

    async def _log(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer `ide.git.log`: the newest commits of the branch.

        Args:
            params: `limit` (default `DEFAULT_COMMITS`, at most `MAX_COMMITS`) and `skip`.

        Returns:
            `{branch, uncommitted, commits: [{id, subject, author, time}], more}`
            (`calu.git_changes.Log`).

        Raises:
            RpcError: As `_read`; `INVALID_PARAMS` if `limit` is no whole number from 1 on or
                `skip` none from 0 on.
        """
        limit = min(MAX_COMMITS, _number(params, "limit", DEFAULT_COMMITS, least=1))
        skip = _number(params, "skip", 0, least=0)
        return asdict(await self._read(lambda changes: changes.log(limit, skip)))

    async def _diff(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer `ide.git.diff`: the files of one change with their diffs.

        Side effect: for the uncommitted changes, a snapshot of the changed files is written into
        a temporary directory. It stays until `close` or until another directory is read.

        Args:
            params: `commit`, a full commit id; null for the uncommitted changes.

        Returns:
            `{files, left_out}` (`calu.git_changes.Changes`).

        Raises:
            RpcError: As `_read`.
        """
        commit = _text(params, "commit")
        return asdict(await self._read(lambda changes: changes.changed(commit)))

    async def _file(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer `ide.git.file`: the diff of one file that `ide.git.diff` had cut.

        Args:
            params: `old` and `new`, the object ids of the file's contents, or null.

        Returns:
            `{hunks, added, removed, binary, cut}` (`calu.git_changes.FileDiff`).

        Raises:
            RpcError: As `_read`.
        """
        old, new = _text(params, "old"), _text(params, "new")
        return asdict(await self._read(lambda changes: changes.file_diff(old, new)))

    async def _comment(self, params: dict[str, Any]) -> Any:
        """Answer `ide.git.comment`: send a comment on one line of a diff into the chat.

        Side effect: the session passes the comment on to the agent and stores it (`comment.add`).

        Args:
            params: `commit` (null for the uncommitted changes), `path` (relative to the
                repository's top level, as `ide.git.diff` gave it), `old` and `new` (the object
                ids of the file's contents), `side` ("before" or "after"), `line` (its number on
                that side) and `text`.

        Returns:
            The session's result: `{comment}`, as it was sent to the agent.

        Raises:
            RpcError: As `_read`; `INVALID_PARAMS` if a parameter is missing; the session's own
                error if it refuses, e.g. because the line does not exist.
        """
        commit, path = _text(params, "commit"), _text(params, "path")
        old, new, side = _text(params, "old"), _text(params, "new"), _text(params, "side")
        text = _text(params, "text")
        if not path or side not in ("before", "after") or not text or not text.strip():
            raise RpcError(INVALID_PARAMS, "a comment needs a path, a side, a line and a text")
        line = _number(params, "line", 0, least=1)

        def contents(changes: GitChanges) -> tuple[str, str, str]:
            """Read both contents and name the file as the session does.

            Args:
                changes: The repository.

            Returns:
                The old content, the new content, and the path relative to the session's directory.
            """
            place = os.path.relpath(changes.top() / path, changes.directory.resolve())
            return changes.content(old), changes.content(new), place

        before, after, place = await self._read(contents)
        return await self._call(
            "comment.add",
            {
                "kind": "diff",
                "path": place,
                "side": side,
                "start_line": line,
                "end_line": line,
                "before_text": _as_git_counts(before),
                "after_text": _as_git_counts(after),
                "ref": f"the parent of commit {commit[:12]}" if commit else "HEAD",
                "text": text,
            },
        )


def _as_git_counts(text: str) -> str:
    """Make a text whose lines an editor counts as git does.

    Args:
        text: A file's content.

    Returns:
        The text with a sign for each carriage return inside a line.
    """
    return LONE_CARRIAGE_RETURN.sub("␍", text)


def _text(params: dict[str, Any], name: str) -> str | None:
    """Read a text parameter.

    Args:
        params: The request's params.
        name: The parameter's name.

    Returns:
        The text; None if it is missing or null.

    Raises:
        RpcError: `INVALID_PARAMS` if it is no string.
    """
    value = params.get(name)
    if value is not None and not isinstance(value, str):
        raise RpcError(INVALID_PARAMS, f"the parameter {name!r} must be a string or null")
    return value


def _number(params: dict[str, Any], name: str, default: int, least: int) -> int:
    """Read a whole number.

    Args:
        params: The request's params.
        name: The parameter's name.
        default: The value when the parameter is missing or null.
        least: The smallest value allowed.

    Returns:
        The number.

    Raises:
        RpcError: `INVALID_PARAMS` if it is no whole number or smaller than `least`.
    """
    value = params.get(name)
    if value is None:
        value = default
    if not isinstance(value, int) or isinstance(value, bool) or value < least:
        raise RpcError(INVALID_PARAMS, f"the parameter {name!r} must be a number from {least} on")
    return value
