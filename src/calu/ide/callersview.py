"""Callers and callees of the code at the cursor: the request `ide.codalu.uses` of `calu ide`.

    editor: a file and a line ── ide.codalu.uses ──► CallersView ──► codalu ──► the checkout
                                                          │
        the unit, its callers, the unclear places,  ◄─────┘
        its callees, what codalu did not resolve

A person asks this, so nothing is decided here and no session is needed. The question goes to a
codalu worker of the bridge's own, which stops after `IDLE_S` without a question. codalu says for
each place whether it uses the unit, or that it cannot tell; the second kind is reported apart.
"""

import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
import anyio.to_thread
from anyio.abc import TaskGroup

from calu.acp.peer import RpcError
from calu.codalu import lookups
from calu.codalu.binary import SHIPPED, locate
from calu.codalu.lookups import Impact, Outlines, Site
from calu.codalu.scope import Scope, scope_of
from calu.codalu.service import SHARED
from calu.codalu.views import ViewLedger
from calu.codalu.worker import CodaluError
from calu.honesty import GitError, run_git
from calu.ide.access import INVALID_PARAMS
from calu.refindex.launch import Launcher, confined
from calu.refindex.search import checkout_files
from calu.unit_texts import TOP

CODALU_FAILED = -32050
"""codalu could not answer: it is not installed, it does not read the file, or no function,
method or class is at the line. The message says which."""

MAX_PLACES = 300
"""The most entries of each list of an answer; a note says how many were left out."""

IDLE_S = 600.0
"""The worker holds the whole checkout in memory, so it stops after this long without a question."""

DIRECTIONS = ("callers", "callees")
"""What `direction` may name; without it an answer has both."""


class CallersView:
    """Answers `ide.codalu.uses` for the files below the editor's workspace."""

    def __init__(
        self,
        workspace: Path,
        setting: Callable[[], Awaitable[str]],
        tasks: TaskGroup,
        launcher: Launcher = confined,
    ) -> None:
        """Remember how to start codalu. Nothing is started yet.

        Args:
            workspace: The editor's workspace folder, resolved.
            setting: Reads `honesty.codalu.binary`; "" for calu's own program.
            tasks: Runs the task that stops an unused worker.
            launcher: How the program is started; another one for tests.
        """
        self._workspace = workspace
        self._setting = setting
        self._tasks = tasks
        self._launcher = launcher
        self._ledger: ViewLedger | None = None
        self._lock = anyio.Lock()
        """One question at a time: a question refreshes the view the one before it used."""
        self._asked_at = 0.0
        self.handlers = {"ide.codalu.uses": self._uses}

    async def close(self) -> None:
        """Stop the worker."""
        async with self._lock:
            await self._release()

    async def _release(self) -> None:
        """Give the ledger and its worker back. The caller holds the lock."""
        ledger, self._ledger = self._ledger, None
        if ledger is not None:
            await ledger.close()
            await SHARED.release(ledger.service)

    async def _stop_when_idle(self, ledger: ViewLedger) -> None:
        """Stop the worker `IDLE_S` after the last question.

        Args:
            ledger: The ledger this task watches; it ends when another one took its place.
        """
        while self._ledger is ledger:
            left = self._asked_at + IDLE_S - time.monotonic()
            if left > 0:
                await anyio.sleep(left)
                continue
            async with self._lock:
                if self._ledger is ledger and time.monotonic() >= self._asked_at + IDLE_S:
                    await self._release()

    async def _ledger_of(self, root: Path) -> ViewLedger:
        """Return the ledger of a checkout. The caller holds the lock.

        Side effects: the bridge keeps one ledger, so one of another checkout is given back,
        and so is one that has stopped asking codalu.

        Args:
            root: The checkout's root directory.

        Returns:
            The ledger; its worker starts with the first question.

        Raises:
            RpcError: `CODALU_FAILED` if there is no codalu program.
        """
        if self._ledger is not None and self._ledger.root == root and not self._ledger.given_up:
            return self._ledger
        await self._release()
        setting = await self._setting()
        binary = locate(setting)
        if binary is None:
            raise RpcError(
                CODALU_FAILED,
                f"codalu is not installed (no program at {setting or SHIPPED}). `calu upgrade` "
                "builds it; its output says why a build failed.",
            )

        def scope(also: frozenset[str]) -> Scope:
            """List the checkout's files, for a worker thread.

            Args:
                also: Files that have to be in the scope, such as one that git ignores.

            Returns:
                The scope: every file is read, and users are reported in every file.

            Raises:
                CodaluError: The files could not be listed.
            """
            found = checkout_files(root)
            if found.problem:
                raise CodaluError(found.problem)
            return scope_of([*found.names, *also], lambda _name: False)

        ledger = ViewLedger(SHARED.acquire(root, binary, self._launcher), scope)
        self._ledger = ledger
        self._asked_at = time.monotonic()
        self._tasks.start_soon(self._stop_when_idle, ledger)
        return ledger

    async def _uses(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer `ide.codalu.uses`: who uses the unit around a line, and what it uses.

        Side effects: starts codalu if it does not run for the file's checkout; codalu reads
        the checkout's files. Nothing is written.

        Args:
            params: `path` (a file inside the workspace, absolute or relative to it), `line`
                (1-based), `text` (the file's text in the editor if it has unsaved changes;
                optional) and `direction` ("callers" or "callees"; both if absent).

        Returns:
            `unit` `{name, path, line}`, and the lists `callers`, `unclear` (codalu cannot
            tell whether the place uses the unit), `callees` and `unresolved` (expressions of
            the unit that codalu resolved to nothing in the project), each at most
            `MAX_PLACES` long, and `notes`: sentences that say where the answer is incomplete.
            Every path is absolute. `_place`, `_callees` have the entries' shapes. An unclear
            place in another programming language is left out, without a note, unless codalu
            models a binding between the two languages.

        Raises:
            RpcError: `INVALID_PARAMS`; `CODALU_FAILED` with the reason.
        """
        raw, line, text = params.get("path"), params.get("line"), params.get("text")
        direction = params.get("direction")
        if not isinstance(raw, str) or not raw:
            raise RpcError(INVALID_PARAMS, "`path` must name a file")
        if not isinstance(line, int) or isinstance(line, bool) or line < 1:
            raise RpcError(INVALID_PARAMS, "`line` must be a line number from 1 on")
        if text is not None and not isinstance(text, str):
            raise RpcError(INVALID_PARAMS, "`text` must be a string")
        if direction is not None and direction not in DIRECTIONS:
            raise RpcError(INVALID_PARAMS, f"`direction` is one of: {', '.join(DIRECTIONS)}")
        file = await anyio.to_thread.run_sync(lambda: (self._workspace / raw).resolve())
        if not file.is_relative_to(self._workspace):
            raise RpcError(INVALID_PARAMS, f"{raw} is not inside the workspace")
        root = await anyio.to_thread.run_sync(_checkout_of, file, self._workspace)
        path = file.relative_to(root).as_posix()
        async with self._lock:
            try:
                ledger = await self._ledger_of(root)
                async with ledger.lock:
                    view = await ledger.present(also=(path,))
                    if text is None:
                        return await _answer(ledger, view, path, line, direction, {})
                    async with ledger.derived(view, {path: text}) as edited:
                        return await _answer(ledger, edited, path, line, direction, {path: text})
            except CodaluError as exc:
                raise RpcError(CODALU_FAILED, f"codalu could not answer: {exc}") from exc
            finally:
                self._asked_at = time.monotonic()


def _checkout_of(file: Path, workspace: Path) -> Path:
    """Find the checkout a file belongs to, which may be a git worktree inside the workspace.

    Args:
        file: The file, resolved.
        workspace: The editor's workspace.

    Returns:
        The top directory git names for the file's directory; the workspace if git names none.
    """
    try:
        top = Path(os.fsdecode(run_git(file.parent, ["rev-parse", "--show-toplevel"])).strip())
    except GitError, OSError:
        return workspace
    top = top.resolve()
    return top if file.is_relative_to(top) else workspace


class _Lines:
    """The lines of the checkout's files, each file read once."""

    def __init__(self, root: Path, texts: dict[str, str]) -> None:
        """Remember the texts that count instead of the files on disk.

        Args:
            root: The checkout's root directory.
            texts: Path relative to `root` -> the text in the editor.
        """
        self._root = root
        self._files = {path: text.splitlines() for path, text in texts.items()}

    async def at(self, path: str, line: int) -> str:
        """Return a line without the blanks around it.

        Args:
            path: The file, relative to the root.
            line: The 1-based line.

        Returns:
            The line, at most 200 characters; "" if the file cannot be read or is shorter.
        """
        if path not in self._files:
            try:
                text = await anyio.Path(self._root / path).read_text("utf-8", "replace")
            except OSError:
                text = ""
            self._files[path] = text.splitlines()
        lines = self._files[path]
        return lines[line - 1].strip()[:200] if 0 < line <= len(lines) else ""


async def _answer(
    ledger: ViewLedger,
    view: str,
    path: str,
    line: int,
    direction: str | None,
    texts: dict[str, str],
) -> dict[str, Any]:
    """Build the answer of `ide.codalu.uses` from one view.

    Args:
        ledger: The checkout's ledger.
        view: The view, with the editor's unsaved text in it.
        path: The file, relative to the checkout's root.
        line: The 1-based line.
        direction: One of `DIRECTIONS`, or None for both.
        texts: The unsaved texts of the view.

    Returns:
        The answer (`CallersView._uses`).

    Raises:
        RpcError: `CODALU_FAILED` if codalu has no facts for the file, or no unit is there.
        CodaluError: codalu gave no answer.
    """
    units = await lookups.outline(ledger, view, path)
    if units is None:
        raise RpcError(
            CODALU_FAILED,
            f"codalu has no facts for {path}: it reads Python, TypeScript, JavaScript, Rust, "
            "Kotlin, Java, C#, C, C++ and CUDA, and only files without a syntax error.",
        )
    name = lookups.unit_around(units, line)
    if name == TOP:
        raise RpcError(CODALU_FAILED, f"No function, method or class is at line {line} of {path}.")
    outlines = Outlines(ledger, view)
    target = f"{await lookups.module_of(ledger, view, path)}.{name}"
    first = next(unit.first_line for unit in units if unit.name == name)
    answer: dict[str, Any] = {
        "unit": {"name": name, "path": str(ledger.root / path), "line": first},
        "callers": [],
        "unclear": [],
        "callees": [],
        "unresolved": [],
    }
    notes: list[str] = []
    if direction != "callees":
        impact = await lookups.impact_of(ledger, view, target)
        if impact is None:
            raise RpcError(CODALU_FAILED, f"codalu does not know who uses {name}.")
        lines = _Lines(ledger.root, texts)
        for site in impact.sites:
            if site.answer in ("reaches", "covered"):
                answer["callers"].append(await _place(ledger.root, site, lines))
            elif site.answer == "unknown" and (site.bound or not site.foreign):
                answer["unclear"].append(await _place(ledger.root, site, lines))
        notes += _limits(impact, name)
    if direction != "callers":
        answer["callees"], answer["unresolved"] = await _callees(
            ledger, view, target, ledger.root / path, outlines
        )
    for kind in ("callers", "unclear", "callees", "unresolved"):
        if (more := len(answer[kind]) - MAX_PLACES) > 0:
            answer[kind] = answer[kind][:MAX_PLACES]
            notes.append(f"{more} more under {kind!r} are not shown.")
    return {**answer, "notes": notes}


async def _place(root: Path, site: Site, lines: _Lines) -> dict[str, Any]:
    """Describe a place that uses the unit, or may use it.

    Args:
        root: The checkout's root directory.
        site: codalu's site.
        lines: The files' lines.

    Returns:
        `path`, `line`, `column` (0-based), `unit` (the unit the place stands in; "" for a
        file's top level), `kind` (codalu's word, such as "call" or "construct"), `text` (the
        line), and `reason`: codalu's reason why it is unclear whether the place reaches the
        unit, or through which other declaration it does; "" for a place that reaches the
        unit directly.
    """
    return {
        "path": str(root / site.path),
        "line": site.line,
        "column": site.column,
        "unit": site.decorates or site.unit,
        "kind": site.kind,
        "text": await lines.at(site.path, site.line),
        "reason": "" if site.answer == "reaches" else site.reason,
    }


def _limits(impact: Impact, name: str) -> list[str]:
    """Say where codalu's list of users is incomplete.

    Args:
        impact: codalu's answer.
        name: The unit's name.

    Returns:
        The sentences; none if codalu read everything and the unit has no use without a name.
    """
    notes: list[str] = []
    if impact.by_convention:
        notes.append(f"The language itself calls {name} without naming it; such uses are missing.")
    unread = impact.unread()
    if unread is None:
        notes.append("Callers may be missing: codalu could not read a part of the project.")
    elif unread:
        shown = ", ".join(unread[:3]) + (", …" if len(unread) > 3 else "")
        notes.append(
            f"Callers may be missing: codalu could not fully read {len(unread)} file(s): {shown}"
        )
    return notes


async def _callees(
    ledger: ViewLedger, view: str, target: str, file: Path, outlines: Outlines
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """List what a unit calls or reads.

    Args:
        ledger: The checkout's ledger.
        view: The view.
        target: codalu's id of the unit.
        file: The unit's file, absolute.
        outlines: The outlines of the view; they have the lines of the definitions.

    Returns:
        The definitions in the project, each once in the order of the first use:
        `{name, path, line, signature}`. And the expressions without one, each once:
        `{expression, path, line}`, with the place in the unit.

    Raises:
        CodaluError: codalu gave no answer.
    """
    found: dict[str, dict[str, Any]] = {}
    unresolved: dict[str, dict[str, Any]] = {}
    for use in (await ledger.ask("callees", view=view, target=target))["callees"]:
        inside = [d for d in use["definitions"] if not d["path"].startswith(lookups.DEPENDENCIES)]
        if not inside:
            expression = str(use["expression"])
            place = {
                "expression": expression,
                "path": str(file),
                "line": int(use["site"]["line"]),
            }
            unresolved.setdefault(expression, place)
        for definition in inside:
            key, path = str(definition["id"]), str(definition["path"])
            if key in found or key == target:
                continue
            name = await outlines.local(path, key)
            found[key] = {
                "name": name or path,
                "path": str(ledger.root / path),
                "line": await _line_of(outlines, path, name),
                "signature": str(definition["unit"]["signature"]),
            }
    return list(found.values()), list(unresolved.values())


async def _line_of(outlines: Outlines, path: str, name: str) -> int:
    """Return the first line of a unit.

    Args:
        outlines: The outlines of the view.
        path: The unit's file, relative to the checkout's root.
        name: The unit's dotted name in the file; "" for the top level.

    Returns:
        The line; 1 for the top level and for a unit the outline does not list.

    Raises:
        CodaluError: codalu gave no answer.
    """
    reply = await outlines.reply(path)
    units = [] if reply is None else reply["units"]
    return next((int(unit["line"]) for unit in units if name and unit["name"] == name), 1)
