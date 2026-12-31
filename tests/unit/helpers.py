"""Shared helpers of the unit tests."""

import ast
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import anyio
from pydantic_ai.models import Model

from calu.checkers.rules import Rules
from calu.config import CheckerConfig, Config
from calu.defaults import default_instructions
from calu.harness.adapters.fake.runner import FakeRunner, FakeScript
from calu.honesty import ReviewFile
from calu.protocol.messages import Event
from calu.session import Session
from calu.setup import CHECKER_DEFAULTS
from calu.setup import recommended_rules as default_rule_rows
from calu.store import CheckerDefinition, MemorySessionStore, ProjectSettings
from calu.testing import fake_models
from calu.unit_texts import EditedUnits, OutlineUnit, edited_units


def default_rules(workspace: Path, replace: dict[str, str] | None = None) -> Rules:
    """Return the `recommended` rule set for `workspace`, plus a command allow list for tests.

    Args:
        workspace: The workspace root.
        replace: List texts (line format of `parse_rules`) that replace whole default lists.
    """
    rules = Rules.from_rows(
        workspace, ((r.list, r.pattern, r.position) for r in default_rule_rows())
    )
    # calu ships no command allow list (D198); the engine's tests keep one as a fixture.
    allowed = (Path(__file__).parent / "fixtures" / "command-allow.txt").read_text(encoding="utf-8")
    with_allow = {name: rules.lists(name) for name in rules._lists}
    fixture = Rules.from_texts(workspace, {"command-allow": allowed})
    with_allow["command-allow"] = fixture.lists("command-allow")
    rules.replace(with_allow)
    if replace:
        lists = {name: rules.lists(name) for name in rules._lists}
        lists.update(Rules.from_texts(workspace, replace)._lists)
        rules.replace(lists)
    return rules


def default_settings(
    workspace: Path,
    config: Config | None = None,
    rules: Rules | None = None,
    model: str = "test:model",
    honesty: bool = False,
) -> ProjectSettings:
    """Return settings with the built-in checkers that `calu setup` enables, and rules for tests.

    Args:
        workspace: The workspace root (for the rules).
        config: The configuration; None uses the defaults.
        rules: The rules; None uses `default_rules` of this module (`calu setup` itself
            loads no rules).
        model: Model string of the checker definitions.
        honesty: True also enables the honesty checker, which `calu setup` seeds switched
            off; it is the only checker that judges honesty (agent/records/PLAN.md D224).

    Returns:
        Settings with the enabled built-in checker definitions (version 1), the rules and
        `config`.
    """
    checkers = {
        name: CheckerDefinition(
            name=name,
            route=route,
            instructions=default_instructions(name),
            model=model,
            # The request limits are those a fresh database holds (`calu.setup`): the changeset
            # checker gets more requests than a step checker (D75). The token limits are a step
            # checker's for all; `calu setup` gives the changeset checker larger ones.
            request_limit=request_limit or CheckerConfig.model_fields["request_limit"].default,
            output_tokens_limit=CheckerConfig.model_fields["output_tokens_limit"].default,
            max_tokens=CheckerConfig.model_fields["max_tokens"].default,
            version=1,
        )
        for name, route, _, request_limit, enabled in CHECKER_DEFAULTS
        # Only the enabled ones: that is what `ConfigStore.load` returns, and the
        # honesty checker is seeded off (agent/records/PLAN.md D85).
        if enabled or (honesty and name == "honesty")
    }
    return ProjectSettings(
        config=config or Config(),
        checkers=checkers,
        rules=rules if rules is not None else default_rules(workspace),
    )


class Recorder:
    """Collects events and lets tests wait for one of a given type."""

    def __init__(self) -> None:
        """Create an empty recorder."""
        self.events: list[Event] = []
        self._changed = anyio.Event()

    async def __call__(self, event: Event) -> None:
        """Record `event` and wake every `wait_for`.

        Args:
            event: The event.
        """
        self.events.append(event)
        self._changed.set()
        self._changed = anyio.Event()

    def of(self, cls: type) -> list[Any]:
        """Return the recorded events of one type.

        Args:
            cls: The event class.
        """
        return [e for e in self.events if isinstance(e, cls)]

    async def wait_for(self, cls: type, count: int = 1, timeout: float = 5) -> list[Any]:
        """Wait until `count` events of type `cls` were recorded.

        Args:
            cls: The event class.
            count: How many are awaited.
            timeout: Seconds before the wait fails.
        """
        with anyio.fail_after(timeout):
            while len(self.of(cls)) < count:
                await self._changed.wait()
        return self.of(cls)


def make_session(
    workspace: Path,
    turns: Sequence[Sequence[dict[str, Any]]],
    config: Config | None = None,
    settings: ProjectSettings | None = None,
    checker_models: dict[str, str | Model] | None = None,
    join_waiting: bool = False,
) -> tuple[Session, Recorder, MemorySessionStore]:
    """Build a session with a scripted fake runner, fake models and an in-memory store.

    Args:
        workspace: The workspace root (usually `tmp_path`).
        turns: The fake runner's script (see `calu.harness.adapters.fake.runner`).
        config: The configuration; None uses the defaults.
        settings: Complete settings; None builds them from `config` and the built-in defaults.
            The write-set snapshots (D31) are kept next to the workspace, not in the user's
            state directory, so a test never writes outside its temporary directory.
        checker_models: Models by checker name; None uses `calu.testing.fake_models()`. A test
            with an extra checker on a route (D81) passes a model for it under its name.
        join_waiting: Whether the fake runner joins user messages that wait together into
            one, as Claude Code does (`FakeScript.join_waiting`).

    Returns:
        The session, the event recorder and the store.
    """
    rec = Recorder()
    store = MemorySessionStore()
    script = FakeScript(turns=[list(t) for t in turns], join_waiting=join_waiting)
    session = Session(
        workspace,
        settings or default_settings(workspace, config),
        store,
        lambda: FakeRunner(script, workspace),
        rec,
        checker_models=checker_models if checker_models is not None else fake_models(),
        snapshot_root=workspace.parent / f"{workspace.name}-snapshots",
    )
    return session, rec, store


class PythonOutline:
    """A stand-in for codalu's outlines: it outlines Python text itself.

    calu parses no code and asks codalu for the units of a file, in the functions
    `_outlines` and `_edited_units` of `calu.session.codalu_link`. A test replaces them with
    the methods `outlines` and `edited` of this class (the fixture `units_named` replaces the
    last one), which start no process and need no codalu program.
    """

    def __init__(self) -> None:
        """Start with no question asked."""
        self.asked: list[str] = []
        """The path of every text that was outlined, one entry per text."""

    async def outlines(
        self, session: object, files: Sequence[ReviewFile]
    ) -> dict[str, tuple[list[OutlineUnit], list[OutlineUnit]]]:
        """Outline the files of a review as `codalu_link._outlines` does.

        Args:
            session: The session, unused.
            files: The files of the review.

        Returns:
            Path -> (the units of the text the review read, the units of the file's
            earlier text, [] if it had none). A file is left out if one of its two texts
            has no outline (`outline_of`).
        """
        found: dict[str, tuple[list[OutlineUnit], list[OutlineUnit]]] = {}
        for file in files:
            now = self.outline_of(file.path, file.text if file.whole else file.content)
            before = [] if file.earlier is None else self.outline_of(file.path, file.earlier)
            if now is not None and before is not None:
                found[file.path] = (now, before)
        return found

    async def edited(
        self, session: object, path: str, before: str, after: str
    ) -> EditedUnits | None:
        """Say which units an edit touches, as `codalu_link._edited_units` does.

        Args:
            session: The session, unused.
            path: The file.
            before: Its text before the edit.
            after: Its text after the edit.

        Returns:
            The units, without new calls; None if a text has no outline (`outline_of`).
        """
        return self.edited_now(path, before, after)

    def edited_now(self, path: str, before: str, after: str) -> EditedUnits | None:
        """Do what `edited` describes, for a test that is not asynchronous.

        Args:
            path: The file.
            before: Its text before the edit.
            after: Its text after the edit.

        Returns:
            As `edited`.
        """
        was, now = self.outline_of(path, before), self.outline_of(path, after)
        return None if was is None or now is None else edited_units(before, after, was, now)

    def outline_of(self, path: str, text: str) -> list[OutlineUnit] | None:
        """Outline a Python text.

        Args:
            path: The file's name, kept in `asked`.
            text: The text.

        Returns:
            Every function and class with its dotted name, its lines and its signature, a
            decorator included, and its docstring; None for a path that does not end in
            `.py` and for text that does not parse.
        """
        self.asked.append(path)
        if not path.endswith(".py"):
            return None
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return None
        found: list[OutlineUnit] = []
        lines = text.splitlines()

        def walk(node: ast.AST, prefix: str) -> None:
            """Collect the definitions below a node.

            Args:
                node: The node.
                prefix: The dotted name of the definition around it, with a dot, or "".
            """
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    first = min([child.lineno, *(d.lineno for d in child.decorator_list)])
                    header = lines[first - 1 : max(child.body[0].lineno - 1, first)]
                    found.append(
                        OutlineUnit(
                            prefix + child.name,
                            first,
                            child.end_lineno or first,
                            "\n".join(header).strip(),
                            ast.get_docstring(child) or "",
                            bound(child),
                        )
                    )
                    walk(child, f"{prefix}{child.name}.")
                else:
                    walk(child, prefix)

        def bound(unit: ast.AST) -> frozenset[str]:
            """Name what a unit's own statements bind.

            Args:
                unit: The unit.

            Returns:
                The assigned and the imported names, without those of the units inside it.
            """
            names: set[str] = set()
            waiting = list(ast.iter_child_nodes(unit))
            while waiting:
                node = waiting.pop()
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    continue
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    names.add(node.id)
                if isinstance(node, ast.alias):
                    names.add(node.asname or node.name.split(".")[0])
                waiting += ast.iter_child_nodes(node)
            return frozenset(names)

        walk(tree, "")
        return [OutlineUnit("", 0, 0, binds=bound(tree)), *found]
