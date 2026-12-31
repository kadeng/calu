"""Which code has to be judged again for honesty after a unit's contract changed.

The contract of a function, method or class is its name, its signature and its doc comment.
Code that uses the unit was judged honest against that contract. When an edit changes it,
the code that uses the unit may no longer say what it does, or may say it again. This module
finds that code (the owner's requirement 50, PLAN D294,
`45923e43:agent/records/notes/honesty-dependencies-design.md`, section 3).

The mechanism does not depend on a language (the owner's requirement 58). This module looks
for the users with a reference index (`calu.refindex`: a word search, and a model that reads
each place). A session asks it only where codalu does not decide who uses a unit
(`calu.session.dependents._judge_dependents`). What differs between languages is who names
the unit around a place:

- In a Python file (`PARSED_SUFFIXES`) this module finds it in the syntax tree.
- In every other file the caller names it (`name_units`; a session takes it from codalu's
  outline of the file, `calu.session.codalu_link._around`): the function, method or class,
  as in Python. Where nobody names it, the unit around a use is not known; the file's
  module then stands in, and the whole file is judged again.

A unit is what the honesty rules call one: a function, method, class, module, script or
test. A file is a unit only as a module or script, for its top-level code (named "").

How it works:

1. The session learns which contracts changed. This module takes no part in that. With
   `honesty.judging` "edits", codalu names the units of the file before and after the edit,
   and the honesty checker names those that do something else for their users
   (`calu.session.dependents._contract_answers`). A file that changed without a checked edit
   (a command rewrote it) is compared through codalu before the next honesty review, with
   the text it had when it was last clean (`calu.session.dependents._follow_command_changes`).
   With "units" the review of the changed files finds the changed contracts
   (`calu.session.review_runs._follow_units`, `_follow_unit_contracts`).
2. `find_dependents` asks the reference index which places use the unit. Every place counts,
   also the ones the index could not decide. Judging a unit once too often is cheaper than
   missing one.
3. Each place is turned into the unit that contains it: the function, method
   or class around it, or the top level of the file. A place in an `import` statement is
   left out: importing a unit does not rely on what it does. An import under another name,
   and an assignment of the unit to a name at the top level of a file or of a class, lead
   to the units that use that name. A decorator line counts for the definition it
   decorates. For a module whose import-time code changed, the places are the import
   statements that name the module, and the unit around each is judged again.
   The session records those units in the honesty state as units to judge again
   (`HonestyState.add_recheck`).

The unit that passes a function on has to name its side effect (the owner, requirement 54).
A receiver such as a sort that calls its comparator stays honest as long as its contract says
that it calls the function it is given. So only the places that name the changed unit matter,
and those are what the search finds.

`users_of_bound_names` and `enclosing_units` give single steps of this to callers that have
their places from elsewhere. `contract_changes` and `import_time_code` compare two versions
of a Python file without codalu; only tests call them now.

What it does not cover yet:

- With `honesty.judging` "edits", a contract change made by a command (not by an edit) in a
  file codalu does not read is not followed. The refinements of step 3 (names given by
  imports and assignments, decorators, code that runs at import) are built for Python.
- Import-time code is followed one module far. A module that imports the changed module is
  judged again; the modules that import that one are not, unless its own import-time code
  changes.
- A name that reaches the unit through more than one file (`b.py` assigns it, `a.py` imports
  that name from `b.py`): only the first file is followed.
- Code in other languages that calls the unit (the owner's decision of 2026-11-27: same
  language first).
"""

import ast
import hashlib
import re
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

import anyio.to_thread

from calu.checkers.symbols import changed_definitions, definition_lines, parsed_definitions
from calu.refindex import Place, ReferenceIndex, Unit
from calu.refindex.search import SearchIndex
from calu.unit_texts import code_lines

type DEFINITION = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
"""A syntax node that names a unit."""

MAX_SOURCE_BYTES = 2_000_000
"""Files larger than this are not parsed to find the unit around a place; such a place counts
for the top level of its file."""


type SeenAs = Literal["promise", "answer", "new", "binds"]
"""What is known about a change of a unit (`ContractChange.seen_as`):

- "promise": its signature or its doc comment has another text, or it is gone.
- "answer": a checker or the reviewer said that its contract changed. The signature and the
  doc comment can be the same, because it does something else for the code that uses it.
- "new": the unit did not exist before.
- "binds": its contract is the same. Units inside it use names that its changed lines bind.
"""


@dataclass(frozen=True)
class ContractChange:
    """One unit whose signature, doc comment or behaviour for its users changed.

    `contract_changes` builds it from two versions of a Python file. A session builds it from
    codalu's units, or from what the honesty checker or the honesty review named.
    """

    path: str
    """The file, relative to the project directory."""
    qualname: str
    """The dotted name in the file, e.g. "Parser.parse"; "" for the module's code that runs
    at import."""
    line: int
    """The line of the definition after the edit (1-based); 0 if it is not known, if the unit
    is gone, and for a module."""
    before: str
    """Its contract before the change, as whoever named the change gave it. A session puts the
    unit's name here when no earlier contract is known. From `contract_changes`:
    its decorators, signature and doc comment; for a removed definition its `def` or `class`
    line and its doc comment; for a module its code that runs at import
    (`import_time_code`)."""
    after: str
    """The same after the change; "" if the definition was removed or renamed."""
    seen_as: SeenAs = "promise"
    """What is known about the change, for the log line (`what`)."""
    numbered: str = ""
    """The unit's name in codalu's outline if the file has another unit of its name before it:
    "Printer.print#2" for the second overload of `print`. "" for every other unit."""

    @property
    def cause(self) -> str:
        """Name the changed unit for the honesty state.

        Returns:
            "path:dotted.name", with the number of `numbered` if there is one: the users of
            two overloads are recorded apart. "path:" for a module's code that runs at import.
        """
        return f"{self.path}:{self.numbered or self.qualname}"

    @property
    def what(self) -> str:
        """Say in words what changed, for a log line.

        Returns:
            For a unit whose contract is the same ("binds"), that names it binds are used
            inside it; "is new" for a unit or a module that did not exist. Else "changed its
            code that runs at import" for a module, "was removed or renamed" for a definition
            that is gone, and for the others that the signature or doc comment changed, or
            that a checker said so of the contract.
        """
        if self.seen_as == "binds":
            return "has the same contract, but binds names that units inside it use"
        if self.seen_as == "new":
            return "is new"
        if not self.qualname:
            return "changed its code that runs at import"
        if not self.after:
            return "was removed or renamed"
        if self.seen_as == "answer":
            return "changed its contract (the honesty checker's answer)"
        return "changed its signature or doc comment"


PARSED_SUFFIXES = (".py", ".pyi")
"""The endings of the files in which this module finds the unit around a place itself, from the
syntax tree. For every other file the caller of `find_dependents` names it (`name_units`)."""


def parses(path: str) -> bool:
    """Tell whether this module parses a file to find the unit around a place.

    Args:
        path: The file's name or path.

    Returns:
        True for a Python file (`PARSED_SUFFIXES`). For any other file `contract_changes`
        returns [], and `enclosing_unit` names no unit.
    """
    return path.endswith(PARSED_SUFFIXES)


def contract_changes(path: str, before: str, after: str) -> list[ContractChange]:
    """List the definitions of a Python file whose name, signature or doc comment changes.

    A definition that exists before the edit and not after it was removed or renamed. It is
    listed with line 0 and an empty `after`, so that the code that still uses its old name is
    judged again. Of a removed class only the class is listed, not its methods.

    The module itself is listed, with the dotted name "", when its code that runs at import
    changes (`import_time_code`), so that the code that imports it is judged again.

    A definition that changes its kind under the same name (`def` to `async def`, a function
    to a class) is not listed. No session calls this function; the tests do.

    Args:
        path: The file, relative to the project directory.
        before: The file's text before the edit.
        after: The file's text after the edit.

    Returns:
        First the changed definitions in the order of the file after the edit, then the
        removed ones, then the module if its import-time code changed. [] for a file that is
        not Python, is too large, or does not parse before or after the edit
        (`calu.checkers.symbols.changed_definitions`).
    """
    later = changed_definitions(before, after, path)
    earlier = {item.name: item for item in changed_definitions(after, before, path)}
    found: list[ContractChange] = []
    for item in later:
        if not (item.header_changed or item.docstring_changed) or item.name not in earlier:
            continue
        old = earlier[item.name]
        found.append(
            ContractChange(
                path=path,
                qualname=item.name,
                line=item.line,
                before=_contract(old.header, old.docstring),
                after=_contract(item.header, item.docstring),
            )
        )
    # A definition that is gone was removed or renamed: the code that still uses the old
    # name relied on a contract that no longer exists.
    now = definition_lines(after, path)
    old = parsed_definitions(before, path)
    new = parsed_definitions(after, path)
    if old is not None and new is not None:
        ran, runs = import_time_code(old[0], before), import_time_code(new[0], after)
        module = [ContractChange(path, "", 0, ran, runs)] if ran != runs else []
    else:
        module = []
    if now is not None and old is not None:
        lines = before.splitlines()
        for name, node in old[1].items():
            if name in now or _inside_gone(name, old[1], now):
                continue
            header = lines[node.lineno - 1].strip() if node.lineno <= len(lines) else name
            found.append(
                ContractChange(
                    path=path,
                    qualname=name,
                    line=0,
                    before=_contract(header, ast.get_docstring(node)),
                    after="",
                )
            )
    return found + module


DEFINING_CALLS = frozenset({
    "Annotated", "ContextVar", "Counter", "Enum", "Field", "Final", "Literal", "Lock",
    "MappingProxyType", "NamedTuple", "NewType", "OrderedDict", "ParamSpec", "Path",
    "PurePath", "PurePosixPath", "RLock", "Struct", "TypeAdapter", "TypeVar", "TypeVarTuple",
    "TypedDict", "bool", "bytes", "cast", "classmethod", "compile", "defaultdict", "deque",
    "dict", "field", "float", "frozenset", "getLogger", "int", "len", "list", "max", "min",
    "namedtuple", "object", "partial", "property", "range", "set", "sorted", "staticmethod",
    "str", "timedelta", "tuple",
})  # fmt: skip
"""Names of calls that only build a value when a module assigns their result to a name:
`log = logging.getLogger(__name__)`, `PATTERN = re.compile(...)`, `T = TypeVar("T")`. Compared
with the last part of the called name, so it is a rule of thumb: it only decides whether the
importers of a module are judged again, never whether the module itself is honest."""

MAX_IMPORT_TIME_CHARS = 4000
"""The longest text `import_time_code` returns; a longer one is cut, with a hash of all of it
at the end, so that a change beyond the cut still shows."""


def import_time_code(tree: ast.Module, source: str) -> str:
    """Return the statements of a module that do something when the module is imported.

    Everything at the top level of a module runs at import. Left out is what only defines:
    imports, functions, classes, the doc comment, and an assignment to a plain name whose
    value calls nothing or only a call named in `DEFINING_CALLS`. Left out as well are a block
    under `if TYPE_CHECKING:` and a block under `if __name__ == "__main__":`, which does not
    run at import. If the `else` branch of such an `if` holds a statement that counts, the
    whole `if` statement is returned. What remains has an effect or changes state outside
    the module's own names: a call as a statement, an assignment to an attribute or an item
    (`os.environ["X"] = ...`, `module.f = g`), a loop, a `with` block, and an `if` or `try`
    block that holds such a statement.

    Args:
        tree: The parsed module.
        source: Its text, to quote the statements as written.

    Returns:
        The statements, one after the other. A text longer than `MAX_IMPORT_TIME_CHARS`
        characters is cut there, and a comment line with a hash of all of it follows. ""
        if the module only defines.
    """
    parts = [ast.get_source_segment(source, node) or ast.unparse(node) for node in _runs(tree.body)]
    text = "\n".join(parts)
    if len(text) > MAX_IMPORT_TIME_CHARS:
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]
        text = f"{text[:MAX_IMPORT_TIME_CHARS]}\n# ... cut; sha256 of all of it: {digest}"
    return text


def _runs(body: Sequence[ast.stmt]) -> list[ast.stmt]:
    """Pick the statements of a module-level block that do more than define.

    Args:
        body: The statements of the module, or of an `if` or `try` block at its top level.

    Returns:
        The statements `import_time_code` describes, in order. An `if` or `try` block is
        returned as a whole when one statement inside it counts.
    """
    found: list[ast.stmt] = []
    for node in body:
        if isinstance(
            node,
            (
                ast.Import,
                ast.ImportFrom,
                ast.FunctionDef,
                ast.AsyncFunctionDef,
                ast.ClassDef,
                ast.Pass,
                ast.TypeAlias,
            ),
        ):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and _only_defines(node):
            continue
        if isinstance(node, ast.If):
            taken = [] if _never_at_import(node.test) else node.body
            if not _runs([*taken, *node.orelse]):
                continue
        if isinstance(node, ast.Try):
            inner = [*node.body, *node.orelse, *node.finalbody]
            for handler in node.handlers:
                inner.extend(handler.body)
            if not _runs(inner):
                continue
        found.append(node)
    return found


def _only_defines(node: ast.Assign | ast.AnnAssign | ast.AugAssign) -> bool:
    """Tell whether an assignment at the top level of a module only binds a name.

    Args:
        node: The assignment.

    Returns:
        True if every target is a plain name (or a tuple of plain names) and the value calls
        nothing but calls named in `DEFINING_CALLS`. False for an assignment to an attribute
        or an item, and for a value that calls anything else or awaits.
    """
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    for target in targets:
        leaves = target.elts if isinstance(target, (ast.Tuple, ast.List)) else [target]
        if not all(isinstance(leaf, ast.Name) for leaf in leaves):
            return False
    if node.value is None:
        return True
    for inner in ast.walk(node.value):
        if isinstance(inner, (ast.Await, ast.Yield, ast.YieldFrom)):
            return False
        if isinstance(inner, ast.Call):
            called = inner.func
            name = (
                called.id
                if isinstance(called, ast.Name)
                else called.attr
                if isinstance(called, ast.Attribute)
                else ""
            )
            if name not in DEFINING_CALLS:
                return False
    return True


def _never_at_import(test: ast.expr) -> bool:
    """Tell whether the block under an `if` at the top level is skipped when importing.

    Args:
        test: The condition of the `if`.

    Returns:
        True for `TYPE_CHECKING` (also as `typing.TYPE_CHECKING`) and for a comparison of
        `__name__` with `==`, as in `if __name__ == "__main__":`.
    """
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    if isinstance(test, ast.Attribute):
        return test.attr == "TYPE_CHECKING"
    return (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__name__"
        and isinstance(test.ops[0], ast.Eq)
    )


def _inside_gone(name: str, earlier: Mapping[str, object], now: Mapping[str, int]) -> bool:
    """Tell whether a definition sits inside another definition that is gone as well.

    Args:
        name: The dotted name of the definition.
        earlier: The definitions before the edit, by dotted name.
        now: The definitions after the edit, by dotted name.

    Returns:
        True if an enclosing definition existed before and is gone now: only the outermost
        gone definition is reported.
    """
    parts = name.split(".")
    for end in range(1, len(parts)):
        outer = ".".join(parts[:end])
        if outer in earlier and outer not in now:
            return True
    return False


@dataclass(frozen=True)
class Dependents:
    """The units that use a changed unit, as far as the index could tell."""

    units: tuple[tuple[str, str], ...]
    """(path, dotted name or "" for the top level of the file) of each unit, sorted."""
    complete: bool = True
    """False if the index did not look at every file; units may then be missing."""
    problem: str = ""
    """Why `complete` is False, or a note from a stage of the index that could not help."""


ALIAS_ROUNDS = 2
"""How many times `find_dependents` follows a unit to a name another file gives it (`from
c import f as hello` in `pkg/__init__.py`, then `from pkg import hello` elsewhere)."""

MAX_ALIASES = 5
"""How many such names one search follows at most."""


type UnitsAround = Callable[[Sequence[tuple[str, int]]], Awaitable[list[str | None]]]
"""Names the unit around each of some places, given as (file relative to the `root` passed
to `find_dependents`, 1-based line): its dotted name, "" for the file's top level, None if
not known."""


async def find_dependents(
    index: ReferenceIndex,
    root: Path,
    change: ContractChange,
    name_units: UnitsAround | None = None,
) -> Dependents:
    """Find the units that use a changed unit.

    Side effects: those of the index (reading the project's files, model calls) and of
    `name_units`; reads the files of the places to find the unit around each.

    Args:
        index: The reference index to ask.
        root: The project directory.
        change: The changed unit.
        name_units: Names the unit around a place in a file calu does not parse itself.
            None: nobody names it, and such a file counts whole, except the changed file
            (see Returns).

    Returns:
        The units around every place the index reported, confirmed or unclear, except places
        in an `import` statement. The changed unit itself is left out, unless it uses itself.
        In a file calu does not parse, that takes the unit's definition line; where it is not
        known, the unit is left out with its uses of itself. In such a file a line that begins
        like a comment or an import (`COMMENT_STARTS`, `IMPORT_STARTS`) is left out too. Where
        nobody names the unit around a place there, the whole file counts ("" as the unit);
        in the changed file itself such a place is left out, and `complete` does not show it.
        A decorator line counts for the definition it decorates. More kinds of use are
        followed within the file of a place:

        - an import that binds the unit under another name (`import f as quiet`): the units
          that use that name; and, when the import is at the top level of its file, the
          units of other files that use the name imported from there (`from pkg import
          quiet`), found by a further search for that name, at most `ALIAS_ROUNDS` deep and
          for at most `MAX_ALIASES` names;
        - a statement at the top level of a file that assigns the unit, or something that
          holds it, to a name (`printer = f`, `HANDLERS = {"x": "f"}`): the units that use
          that name;
        - a statement in a class body that assigns it to a name (`handler = f`): the methods
          of that class that read the name as an attribute (`self.handler`).

        For a method with a double-underscore name (`__init__`, `__call__`, `__enter__`),
        which code calls without naming it, the places are those of its class, not of the
        method's name. For a module (`change.qualname` is ""), the places are the import
        statements that name the module, found by the word search alone without a model, and
        the unit around each is returned: the top level of the importing file, or the
        function that imports.
    """
    if not change.qualname:
        return await _importers(index, root, change.path)
    owner = _dunder_owner(change.qualname)
    guessed = 0
    if owner:
        targets = [Unit(change.path, owner, _definition_line(root, change.path, owner))]
    else:
        line = change.line
        if not line and parses(change.path):
            # A unit the review or a checker named has no line. Without one the search
            # would count the definition itself as a use, and the unit as its own user.
            line = _definition_line(root, change.path, change.qualname)
        if not line and change.after and not parses(change.path):
            # A unit the checker named has no line. The first line of the file that holds
            # the name in code is taken for its definition, which the judge is shown.
            line = guessed = _name_line(root, change.path, change.qualname.rsplit(".", 1)[-1])
        targets = [Unit(change.path, change.qualname, line)]
    complete, problem = True, ""
    # Per file: its tree, the unit around each line and the lines of its import statements,
    # computed once, because a common name has hundreds of places in one file.
    files: dict[str, tuple[ast.Module, list[str], list[tuple[int, int]]] | None] = {}
    units: set[tuple[str, str]] = set()
    name = change.qualname.rsplit(".", 1)[-1]
    # Each round searches for the unit under one name; an import at the top level of a
    # file that binds it under another name adds a round for that name (`ALIAS_ROUNDS`).
    # The first name is that of the target, which is the class for a method such as `__init__`.
    rounds: list[tuple[list[Unit], str]] = [(targets, targets[0].name)]
    # The definition lines of the changed unit, for the files calu does not parse.
    own_lines = {(target.path, target.line) for target in targets if target.line}
    aliased: set[tuple[str, str]] = set()
    for depth in range(ALIAS_ROUNDS + 1):
        following: list[tuple[list[Unit], str]] = []
        for round_targets, round_name in rounds:
            places = []
            for target in round_targets:
                found = await index.referrers(target)
                places.extend((*found.referrers, *found.unclear))
                complete = complete and found.complete
                problem = problem or found.problem
            if guessed and depth == 0:
                # The search left the guessed line out as the unit's definition. It may be
                # a use that stands above the definition, so it counts as a place too. If
                # it is the definition, the rule for the unit's own line drops it below.
                places.append(Place(change.path, guessed, 0))
            # Places in files calu cannot parse: `name_units` names the unit around each.
            foreign = sorted({(p.path, p.line) for p in places if not parses(p.path)})
            names = [None] * len(foreign) if name_units is None else await name_units(foreign)
            outlined = dict(zip(foreign, names, strict=True))
            for place in places:
                if place.path not in files:
                    parsed = _parse(root, place.path)
                    files[place.path] = (
                        None
                        if parsed is None
                        else (parsed, _line_units(parsed), _import_spans(parsed))
                    )
                known = files[place.path]
                if known is None:
                    if _is_comment(place.text) or place.text.startswith(IMPORT_STARTS):
                        # A comment only mentions the unit, and an import does not rely on
                        # what it does; for a parsed language the word search and
                        # `_in_import` see to that.
                        continue
                    unit = outlined.get((place.path, place.line))
                    if unit is None:
                        # Nobody outlines this file: the unit is not known, so the
                        # file's module stands in for it and the whole file is judged. The
                        # changed file itself is left out then: the checker of the edit
                        # judged it with the change before its eyes.
                        if place.path != change.path:
                            units.add((place.path, ""))
                    elif not (
                        place.path == change.path
                        and unit.rsplit(".", 1)[-1] == name
                        and (not own_lines or (place.path, place.line) in own_lines)
                    ):
                        # The unit around the place, except the changed unit's own
                        # definition: its line where that is known, otherwise every place
                        # inside the unit. A use of the unit inside itself counts.
                        units.add((place.path, unit))
                    continue
                tree, around, imports = known
                if any(first <= place.line <= last for first, last in imports):
                    aliases = _aliases(tree, place.line, round_name)
                    units.update((place.path, unit) for unit in _users(tree, aliases))
                    inside = around[place.line - 1] if 1 <= place.line <= len(around) else ""
                    at_top = inside == ""
                    if at_top and depth < ALIAS_ROUNDS:
                        # Other files can import the unit under this name from here.
                        for alias in sorted(aliases):
                            if len(aliased) < MAX_ALIASES and (place.path, alias) not in aliased:
                                aliased.add((place.path, alias))
                                following.append(([Unit(place.path, alias, place.line)], alias))
                    continue
                unit = around[place.line - 1] if 1 <= place.line <= len(around) else ""
                units.add((place.path, unit))
                units.update((place.path, user) for user in _bound_users(tree, unit, place.line))
        rounds = following
        if not rounds:
            break
    return Dependents(tuple(sorted(units)), complete=complete, problem=problem)


async def _importers(index: ReferenceIndex, root: Path, path: str) -> Dependents:
    """Find the units that import a module of the project.

    Side effects: the word search reads the project's files; the files that hold the module's
    name are parsed. No model and no code navigator is asked: whether an import statement
    names the module is read from its syntax.

    Args:
        index: The session's index. Its word search is used (`search` of a combined index),
            or the index itself if it has none.
        root: The project directory.
        path: The module's file, relative to it.

    Returns:
        The unit around every import statement that names the module (`_imports`): "" for
        an import at the top level of a file, else the function or class around it.
    """
    parts = list(Path(path).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    if not parts:
        return Dependents(())
    search = cast("SearchIndex", getattr(index, "search", index))

    def importing() -> Dependents:
        """Look the module's name up in the Python files, and parse those that hold it.

        Returns:
            The result of `_importers`.
        """
        files, problem = search.naming(parts[-1], (".py", ".pyi"))
        units: set[tuple[str, str]] = set()
        for file, text in files.items():
            if file == path or not _may_import(text, parts[-1]):
                continue
            tree = _parse(root, file)
            if tree is not None:
                units.update((file, enclosing(tree, at)) for at in _imports(tree, file, parts))
        return Dependents(tuple(sorted(units)), complete=not problem, problem=problem)

    # In a worker thread: a common name stands in hundreds of files. On the event loop, parsing
    # them stopped every session of `calu serve` for seconds.
    return await anyio.to_thread.run_sync(importing)


_IMPORT = re.compile(r"\b(?:from|import)\b")


def _opened(line: str) -> int:
    """Count the parentheses a line of Python opens and does not close.

    Args:
        line: The line. What follows its first "#" does not count: a parenthesis in a comment
            does not close a statement.

    Returns:
        The number of "(" less that of ")"; negative if the line closes more than it opens.
    """
    code = line.partition("#")[0]
    return code.count("(") - code.count(")")


def _may_import(text: str, name: str) -> bool:
    """Rule out, without parsing it, that a Python file has an import statement with a name.

    Args:
        text: The file's text.
        name: A part of an imported name.

    Returns:
        False if no such statement holds the name; True if one may. Looked at is the text after
        each word "from" or "import", to the end of its line, or as far as a backslash at a line's
        end or an open parenthesis takes the statement. So the word in a string or a comment also
        gives True.
    """
    lines = text.splitlines()
    word = re.compile(rf"(?<![\w]){re.escape(name)}(?![\w])")
    at = 0
    while at < len(lines):
        begins = _IMPORT.search(lines[at])
        at += 1
        if begins is None:
            continue
        said = [lines[at - 1][begins.start() :]]
        depth = _opened(said[0])
        while at < len(lines) and (depth > 0 or said[-1].endswith("\\")):
            said.append(lines[at])
            depth += _opened(lines[at])
            at += 1
        if word.search("\n".join(said)):
            return True
    return False


def _imports(tree: ast.Module, importer: str, module: Sequence[str]) -> list[int]:
    """Find the import statements of a file that import a module of the project.

    A module `src/pkg/c.py` can be imported as `src.pkg.c`, `pkg.c` or `c`, depending on
    the import path, so each of these names counts. An import of something inside a package
    (`import pkg.c.d`, `from pkg.c import d`) also runs the package's `__init__.py`, so it
    counts for the package. A match by name alone can be a module of the same name from
    elsewhere; that costs one more honesty check.

    Args:
        tree: The parsed importing file.
        importer: The importing file, relative to the project directory.
        module: The path of the module without its suffix, in parts; for an `__init__.py`
            the parts of its directory.

    Returns:
        The line of each statement that names the module.
    """
    found: list[int] = []
    wanted = {tuple(module[start:]) for start in range(len(module))}

    def names(dotted: Sequence[str]) -> bool:
        """Tell whether a dotted name is the module, or lies inside it.

        Args:
            dotted: The parts of an imported name.

        Returns:
            True if the name or one of its leading parts is one of the module's names.
        """
        return any(tuple(dotted[:end]) in wanted for end in range(1, len(dotted) + 1))

    for node in _statements(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, ast.Import):
            if any(names(alias.name.split(".")) for alias in node.names):
                found.append(node.lineno)
            continue
        base = node.module.split(".") if node.module else []
        if node.level:
            # A relative import: resolve it against the importing file's directory, which
            # gives the whole path, so only the whole path of the module matches.
            folder = list(Path(importer).parent.parts)
            folder = folder[: len(folder) - (node.level - 1)] if node.level > 1 else folder
            wanted_here = {tuple(module)}
            base = [*folder, *base]
        else:
            wanted_here = wanted
        for alias in node.names:
            dotted = [*base, alias.name]
            if any(tuple(dotted[:end]) in wanted_here for end in range(1, len(dotted) + 1)):
                found.append(node.lineno)
                break
    return found


def _statements(tree: ast.Module) -> Iterator[ast.stmt]:
    """Yield every statement of a file, nested ones included, without looking into expressions.

    Args:
        tree: The parsed file.

    Yields:
        The statements, in no particular order.
    """
    blocks: list[ast.AST] = [tree]
    while blocks:
        block = blocks.pop()
        for name in ("body", "orelse", "finalbody", "handlers", "cases"):
            for inner in getattr(block, name, ()):
                blocks.append(inner)
                if isinstance(inner, ast.stmt):
                    yield inner


COMMENT_STARTS = ("//", "/*", "--", ";", "%", '"""', "'''", "# ", "#!")
"""How a line begins that is a comment in most languages, or the quotes of a docstring
(`_is_comment`). "#" counts only before a space or "!", because `#include` and `#[derive]` are
code."""

STAR_COMMENT = re.compile(r"\*+(\s|/|$)")
"""How a line inside a block comment begins: stars, then white space, a slash or the end of the
line. A star right before a name (`*total += step(3);`) writes through a pointer, which is code."""

IMPORT_STARTS = (
    "import ", "from ", "use ", "pub use ", "#include", "using ", "extern crate ", "require ",
    "require(", "export {", "export * ", "package ", "mod ", "pub mod ",
)  # fmt: skip
"""How a line begins that only imports or declares a module in common languages: such a
line names a unit without relying on what it does."""


def _is_comment(text: str) -> bool:
    """Tell whether a line of a file calu cannot parse looks like a comment.

    `_name_line` skips such lines, and `find_dependents` does not count them as a use.

    Args:
        text: The line, without white space at its start.

    Returns:
        True if it begins like a comment or a docstring (`COMMENT_STARTS`), or like a line
        inside a block comment (`STAR_COMMENT`). A statement written with a space after its
        star (`* p = f();`) cannot be told from the latter and also gives True.
    """
    return text.startswith(COMMENT_STARTS) or STAR_COMMENT.match(text) is not None


def _name_line(root: Path, path: str, name: str) -> int:
    """Find the first line of a file that holds a name outside a comment line.

    In the file that defines a unit this is usually its definition or a declaration of it.
    It can be a use that stands above the definition. The word search leaves the place on
    that line out as the definition itself, so `find_dependents` counts the line as a
    place again.

    Args:
        root: The project directory.
        path: The file, relative to it.
        name: The bare name.

    Returns:
        The 1-based line; 0 if the file cannot be read, is larger than `MAX_SOURCE_BYTES`,
        or has no such line.
    """
    try:
        data = (root / path).read_bytes()
    except OSError:
        return 0
    if len(data) > MAX_SOURCE_BYTES:
        return 0
    word = re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$])")
    for number, line in enumerate(code_lines(data.decode("utf-8", errors="replace")), start=1):
        if not _is_comment(line.lstrip()) and word.search(line):
            return number
    return 0


def _dunder_owner(qualname: str) -> str:
    """Name the class of a method that code calls without naming it.

    Args:
        qualname: The dotted name of the changed unit.

    Returns:
        The class's dotted name for a method such as `Cls.__init__` or `Cls.__call__`; ""
        for anything else.
    """
    owner, _, last = qualname.rpartition(".")
    if owner and last.startswith("__") and last.endswith("__"):
        return owner
    return ""


def _definition_line(root: Path, path: str, qualname: str) -> int:
    """Find the line of a definition in a file of the project.

    Args:
        root: The project directory.
        path: The file, relative to it.
        qualname: The dotted name.

    Returns:
        The 1-based line of its `def` or `class`; 0 if the file does not define it or cannot
        be read.
    """
    try:
        text = (root / path).read_text("utf-8", errors="replace")
    except OSError:
        return 0
    return (definition_lines(text, path) or {}).get(qualname, 0)


def _aliases(tree: ast.Module, line: int, name: str) -> set[str]:
    """List the names under which an import statement binds a unit.

    Args:
        tree: The parsed file.
        line: A line of the import statement.
        name: The unit's bare name.

    Returns:
        The `as` names of the statement's entries that import `name`; empty if it imports
        it under its own name.
    """
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if not node.lineno <= line <= (node.end_lineno or node.lineno):
            continue
        for alias in node.names:
            if alias.asname and alias.name.rsplit(".", 1)[-1] == name:
                found.add(alias.asname)
    return found


def _assigned(body: Sequence[ast.stmt], line: int) -> set[str]:
    """List the names in the targets of the assignment around a line.

    Args:
        body: The statements at the top level of a file, or of a class body.
        line: A line of that block.

    Returns:
        The names the statement assigns (`a = ...`, `a: T = ...`, `a, b = ...`), and for an
        attribute or an item every name its target reads (`HANDLERS` and `key` for
        `HANDLERS[key] = ...`); empty if the statement around the line is no assignment.
    """
    for node in body:
        if not node.lineno <= line <= (node.end_lineno or node.lineno):
            continue
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
        else:
            return set()
        return {
            leaf.id for target in targets for leaf in ast.walk(target) if isinstance(leaf, ast.Name)
        }
    return set()


def _users(tree: ast.Module, names: set[str]) -> set[str]:
    """Name the units of a file that read one of some names.

    Args:
        tree: The parsed file.
        names: Bare names bound in the file.

    Returns:
        The dotted name of the unit around each read of one of the names ("" for the top
        level of the file).
    """
    if not names:
        return set()
    return {
        enclosing(tree, node.lineno)
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and node.id in names and isinstance(node.ctx, ast.Load)
    }


def _definition(tree: ast.Module, dotted: str) -> DEFINITION | None:
    """Find a definition of a file by its dotted name.

    Args:
        tree: The parsed file.
        dotted: The name, e.g. "Parser.parse".

    Returns:
        The function or class; None if the file defines none of that name.
    """
    scope: ast.AST = tree
    for part in dotted.split("."):
        stack = list(ast.iter_child_nodes(scope))
        inner = None
        while stack and inner is None:
            node = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner = node if node.name == part else None
            elif not isinstance(node, ast.expr):
                stack.extend(ast.iter_child_nodes(node))
        if inner is None:
            return None
        scope = inner
    return (
        scope if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else None
    )


def _attribute_users(owner: ast.ClassDef, names: set[str]) -> set[str]:
    """Name the methods of a class that read one of some names as an attribute.

    Args:
        owner: The class.
        names: Names bound in the class body.

    Returns:
        The names of the methods defined directly in the class that read `x.<name>` for one
        of the names, on any object (`self.handler`, `cls.handler`, `Runner.handler`).
    """
    if not names:
        return set()
    return {
        method.name
        for method in owner.body
        if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(
            isinstance(node, ast.Attribute)
            and node.attr in names
            and isinstance(node.ctx, ast.Load)
            for node in ast.walk(method)
        )
    }


def _bound_users(tree: ast.Module, unit: str, line: int) -> set[str]:
    """Name the units that read a name which a line outside every function body binds.

    `TOTAL = default_limit()` at the top level gives `TOTAL` a value that comes from
    `default_limit`, so a function of the file that reads `TOTAL` relies on it too. The
    same holds for an attribute bound in a class body and the methods that read it.

    Args:
        tree: The parsed file.
        unit: The unit around the line: "" for the top level, or a dotted name.
        line: The 1-based line of a use.

    Returns:
        For a line at the top level: the units of the file that read a name in the targets
        of the line's assignment (`_assigned`, `_users`). For a line in a class body: the
        methods of that class that read such a name as an attribute, by their dotted names
        (`_attribute_users`). Empty for a line inside a function or method, and for a
        statement that assigns nothing.
    """
    if unit == "":
        return _users(tree, _assigned(tree.body, line))
    owner = _definition(tree, unit)
    if isinstance(owner, ast.ClassDef):
        return {
            f"{unit}.{method}" for method in _attribute_users(owner, _assigned(owner.body, line))
        }
    return set()


def users_of_bound_names(
    root: Path,
    places: Sequence[tuple[str, int, str]],
    texts: Mapping[str, str | None] | None = None,
) -> dict[tuple[str, int, str], set[str]]:
    """Find, for uses outside function bodies, the units that read what those lines bind.

    The search for the code that uses a changed unit follows a name one step when the use
    stands at the top level of a file or in a class body (`_bound_users`). A caller that
    gets its places from somewhere else, such as codalu, asks here for the same step.

    Side effects: parses each named file that calu parses, once, and reads it if `texts`
    does not name it.

    Args:
        root: The project directory.
        places: (file relative to `root`, 1-based line, the unit around the line: "" for
            the top level) per place.
        texts: File -> the text the places were found in, for the files whose text on disk
            can be another one; None as the text of a file that did not exist.

    Returns:
        Place -> the units of its file that read a name the place's line binds, for the
        places that have such a unit. A place in a file calu does not parse, in a file
        that cannot be parsed, or inside a function has no entry.
    """
    trees: dict[str, ast.Module | None] = {}
    found: dict[tuple[str, int, str], set[str]] = {}
    for place in places:
        path, line, unit = place
        if not parses(path):
            continue
        if path not in trees:
            if texts is None or path not in texts:
                trees[path] = _parse(root, path)
            else:
                text = texts[path]
                trees[path] = None if text is None else _parse_source(text.encode())
        tree = trees[path]
        users = set[str]() if tree is None else _bound_users(tree, unit, line)
        if users:
            found[place] = users
    return found


def enclosing(tree: ast.Module | None, line: int) -> str:
    """Name the innermost function, method or class that contains a line.

    A decorator line belongs to the definition it decorates.

    Args:
        tree: The parsed file; None for a file that could not be parsed.
        line: The 1-based line.

    Returns:
        Its dotted name, e.g. "Parser.parse"; "" when the line is at the top level of the
        file, or the file could not be parsed.
    """
    names: list[str] = []
    scope: ast.AST | None = tree
    while scope is not None and (inner := _definition_at(scope, line)) is not None:
        names.append(inner.name)
        scope = inner
    return ".".join(names)


def enclosing_unit(root: Path, path: str, line: int) -> str | None:
    """Name the unit around a line of a file of the project.

    Side effects: reads and parses the file.

    Args:
        root: The project directory.
        path: The file, relative to it.
        line: The 1-based line.

    Returns:
        The dotted name of the innermost function, method or class around the line. "" for
        the top level of the file, and for a file that is not Python or does not parse. None
        if the line belongs to an `import` statement, which uses nothing.
    """
    tree = _parse(root, path)
    if tree is not None and _in_import(tree, line):
        return None
    return enclosing(tree, line)


type ParsedFiles = dict[str, tuple[list[str], list[tuple[int, int]]]]
"""Per file what `enclosing_units` needs of it:

- the unit around each line (`_line_units`); empty for a file that cannot be parsed;
- the first and the last line of each of its import statements."""


def _line_units(tree: ast.Module) -> list[str]:
    """Name the innermost function, method or class around every line of a file.

    Args:
        tree: The parsed file.

    Returns:
        Entry `line - 1` is what `enclosing(tree, line)` returns. Lines after the last
        definition have no entry; they are at the top level.
    """
    names: list[str] = []

    def fill(scope: ast.AST, prefix: str) -> None:
        """Write the names of the definitions directly in a scope, then of those inside.

        Args:
            scope: A module, function or class.
            prefix: The dotted name of the scope with a trailing dot; "" for the module.
        """
        stack = list(ast.iter_child_nodes(scope))
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = prefix + node.name
                first, end = _first_line(node), node.end_lineno or node.lineno
                if len(names) < end:
                    names.extend([""] * (end - len(names)))
                names[first - 1 : end] = [name] * (end - first + 1)
                # After the outer name, so that the inner one replaces it on its lines.
                fill(node, f"{name}.")
            elif not isinstance(node, ast.expr):
                stack.extend(ast.iter_child_nodes(node))

    fill(tree, "")
    return names


def enclosing_units(
    root: Path, places: Sequence[tuple[str, int]], parsed: ParsedFiles | None = None
) -> list[str | None]:
    """Name the unit around each of many lines; each file is read and parsed once.

    Side effects: reads and parses the files of the places that `parsed` does not hold, and
    adds them to `parsed`.

    Args:
        root: The project directory.
        places: (path relative to the project directory, 1-based line) per place.
        parsed: Files parsed by earlier calls, to reuse. The caller keeps it only as long
            as it accepts that a file changed meanwhile is read as it was. None reads every
            file of this call once.

    Returns:
        Per place what `enclosing_unit` returns for it, in the same order.
    """
    known: ParsedFiles = {} if parsed is None else parsed
    found: list[str | None] = []
    for path, line in places:
        if path not in known:
            tree = _parse(root, path)
            spans = [] if tree is None else _import_spans(tree)
            known[path] = ([] if tree is None else _line_units(tree), spans)
        units, spans = known[path]
        if any(first <= line <= last for first, last in spans):
            found.append(None)
        else:
            found.append(units[line - 1] if 1 <= line <= len(units) else "")
    return found


def _definition_at(scope: ast.AST, line: int) -> DEFINITION | None:
    """Find the definition directly in a scope that contains a line.

    A definition inside an `if`, `try`, `with` or loop block belongs to the scope around the
    block, as in `calu.checkers.symbols`.

    Args:
        scope: A module, function or class.
        line: The 1-based line.

    Returns:
        The function or class, or None if the line is in the scope's own code.
    """
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if _first_line(node) <= line <= (node.end_lineno or node.lineno):
                return node
        elif not isinstance(node, ast.expr):
            stack.extend(ast.iter_child_nodes(node))
    return None


def _import_spans(tree: ast.Module) -> list[tuple[int, int]]:
    """List the lines of a file's import statements.

    Args:
        tree: The parsed file.

    Returns:
        The first and the last line (1-based) of each `import` and `from ... import`
        statement, anywhere in the file.
    """
    return [
        (node.lineno, node.end_lineno or node.lineno)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
    ]


def _first_line(node: DEFINITION) -> int:
    """Give the first line of a definition, its decorators included.

    Args:
        node: The function or class.

    Returns:
        The 1-based line of its first decorator, or of its `def` or `class` keyword.
    """
    return min([node.lineno, *(decorator.lineno for decorator in node.decorator_list)])


def _in_import(tree: ast.Module, line: int) -> bool:
    """Say whether a line belongs to an `import` or `from ... import` statement.

    Args:
        tree: The parsed file.
        line: The 1-based line.

    Returns:
        True if an import statement spans the line.
    """
    return any(
        isinstance(node, (ast.Import, ast.ImportFrom))
        and node.lineno <= line <= (node.end_lineno or node.lineno)
        for node in ast.walk(tree)
    )


def _parse(root: Path, path: str) -> ast.Module | None:
    """Parse one Python file of the project.

    Args:
        root: The project directory.
        path: The file, relative to it.

    Returns:
        The syntax tree; None for another file type, a file that is too large or cannot be
        read, or one that does not parse.
    """
    if not path.endswith((".py", ".pyi")):
        return None
    try:
        return _parse_source((root / path).read_bytes())
    except OSError:
        return None


def _parse_source(data: bytes) -> ast.Module | None:
    """Parse the content of a Python file.

    Args:
        data: The content.

    Returns:
        The syntax tree; None for a content that is too large or does not parse.
    """
    if len(data) > MAX_SOURCE_BYTES:
        return None
    try:
        return ast.parse(data.decode("utf-8", errors="replace"))
    except SyntaxError, ValueError, RecursionError:
        return None


def _contract(header: str, docstring: str | None) -> str:
    """Write a definition's contract as one text.

    Args:
        header: Its decorators and signature, as in the file.
        docstring: Its docstring, cleaned; None if it has none.

    Returns:
        The header, and the docstring below it in triple quotes if there is one.
    """
    if docstring is None:
        return header
    return f'{header}\n    """{docstring}"""'
