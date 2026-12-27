"""The slow and complete reference index: a word search over the project's files.

It answers the question "where does the name of this function, method or class occur?".
It cannot tell whether an occurrence really means that unit or something else with the same
name. So it confirms nothing: every place it reports is "unclear" and someone else has to
decide.

Which files it reads:

- In a git repository: the tracked files and the untracked files, but not what git ignores.
  Library folders such as `.venv` and `node_modules` are normally ignored, so they are
  skipped.
- Outside a git repository: every file below the project directory, except what lies in
  another repository or git worktree below it.
- Never: the files of a git worktree nested in the directory (`SearchIndex.nested`), which
  is a checkout of its own, and the files the caller leaves out (`SearchIndex.left_out`).

By default only files of the unit's own language are read (`same_language`): for a Python
unit the Python files. Whether code in one language calls code in another is a harder
question, left for later (the owner, 2026-11-27). On calu, 40 % of all hits for Python units
were unrelated uses of the same word in the Kotlin and TypeScript extensions.

What counts as a hit: the unit's bare name as a whole word. `add_user` is found in
`x.add_user(1)`, and not in `add_user_later`.

Hits it leaves out, and only counts:

- The definition of the unit itself.
- Every hit in a prose file, such as Markdown or plain text (`PROSE_SUFFIXES`). A document
  describes code. It contains no function that could depend on the unit.
- In a Python file, a hit in a comment.
- In a Python file, a hit in a string that only mentions the name. A string that is exactly
  the name, or a dotted path ending with it ("pkg.mod.add_user"), is kept: that is how
  `getattr` and configuration files refer to code.

For a method of a Python class there is one more rule. In another file, a method can only be
reached through an object or a class: `store.save()`, `Store.save`, `super().save()`. A bare
word `save` there is something else: a variable, a parameter, a keyword argument, another
function. So in files other than the unit's own, a hit is kept only when a dot comes right
before the name, or when it is a string that names the method. In the unit's own file every
hit is kept: a class body can use its own methods by their bare name (`@save.setter`). On
calu this rule removed about half of the hits for methods.

Comments and strings are recognised only in Python files, with the standard library's
`tokenize`. A Python file that cannot be tokenized, and every file of another language, is
searched as plain text. No project code is imported or run. In another language a hit in a
comment or a string is a place like any other. The judge settles it, or it stays a use to
be judged (the owner, 2026-12-05).
"""

import ast
import io
import os
import re
import subprocess
import tokenize
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import anyio

from calu import debuglog
from calu.refindex.model import PLACE_TEXT_CHARS, Place, Referrers, Unit
from calu.unit_texts import code_lines

MAX_FILES = 50_000
"""Most files one search reads; a larger project is answered as not complete."""

MAX_FILE_BYTES = 2_000_000
"""Files larger than this are not searched; the answer is then not complete."""

PROSE_SUFFIXES = (".md", ".markdown", ".rst", ".txt", ".adoc")
"""File names that hold prose, not code. A project's documents name its functions all the
time: on calu more than half of all hits were in such files."""

LANGUAGES: tuple[tuple[str, ...], ...] = (
    (".py", ".pyi"),
    (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"),
    (".kt", ".kts"),
    (".java",),
    (".rs",),
    (".go",),
    (".c", ".h", ".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx", ".inl", ".ipp", ".cu", ".cuh"),
    (".sh", ".bash"),
)
"""File name endings that belong to one language, for `SearchIndex.same_language`. JavaScript
and TypeScript count as one, and so do C, C++ and CUDA, because they call each other directly."""


def language_of(path: str) -> tuple[str, ...] | None:
    """Name the language a file's code is written in, by the file's name.

    Args:
        path: The file's name or path.

    Returns:
        The group of `LANGUAGES` the name ends with; None for a file of no listed
        language, such as a configuration file.
    """
    return next((group for group in LANGUAGES if path.endswith(group)), None)


GIT_TIMEOUT_S = 20.0
"""Longest the listing of the files may take."""


@dataclass(frozen=True)
class CheckoutFiles:
    """The files of one checkout, as `checkout_files` lists them."""

    names: list[str]
    """The paths relative to the checkout's root, sorted."""
    by_git: bool
    """True if git listed them: its tracked files and the untracked ones it does not ignore.
    False if the directory was walked."""
    problem: str = ""
    """Why the files could not be listed; "" if they were. `names` is then empty."""


def checkout_files(root: Path, nested: Sequence[str] = ()) -> CheckoutFiles:
    """List the files of a checkout: what the word search reads and what codalu is given.

    Both take their files from here, so they cannot disagree about what the project is
    (`lib/codalu/CALU_INTEGRATION_DESIGN.md`, section 6.1).

    In a git repository git lists the files (`git ls-files --cached --others
    --exclude-standard`). Elsewhere the directory is walked, without directories named
    `.git` and without directories that hold a `.git` of their own (another repository or a
    git worktree). Either way the files below `nested` are dropped.

    Side effects: runs git in `root`, for at most `GIT_TIMEOUT_S`, or walks the directory.
    At level DEBUG the current debug log names the git command and its duration
    (`calu.debuglog.run`).

    Args:
        root: The checkout's root directory.
        nested: Directories below `root`, relative to it, that are checkouts of their own.

    Returns:
        The files; with `problem` set and no file if git could not be started or ran out
        of time.
    """
    inside = tuple(name.rstrip("/") + "/" for name in nested if name.strip("/."))
    try:
        done = debuglog.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=root,
            capture_output=True,
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return CheckoutFiles([], False, f"The files could not be listed ({type(exc).__name__}).")
    by_git = done.returncode == 0
    if by_git:
        names = sorted(set(os.fsdecode(done.stdout).split("\0")) - {""})
    else:
        names = []
        for directory, below, files in os.walk(root):
            relative = os.path.relpath(directory, root)
            below[:] = [
                name
                for name in below
                if name != ".git" and not os.path.lexists(os.path.join(directory, name, ".git"))
            ]
            names.extend(
                os.path.normpath(os.path.join(relative, name))
                for name in files
                if os.path.isfile(os.path.join(directory, name))
            )
        names.sort()
    if inside:
        names = [name for name in names if not name.startswith(inside)]
    return CheckoutFiles(names, by_git)


@dataclass
class _Lexed:
    """The tokens of a Python source that `_outside` needs, for any name."""

    names: dict[str, list[tuple[tuple[int, int], bool]]]
    """Per name its occurrences in the code: (line, column), and whether it comes right
    after a dot."""
    texts: list[tuple[bool, str, tuple[int, int]]]
    """The comments and strings: whether it is a comment, its text, and where it starts."""


MAX_KEPT_HITS = 200_000
"""How many per-file results a `SearchMemo` may hold when a pass starts: with this many or
more, `SearchMemo.begin` forgets all of them. Within a pass it may hold more."""

type _FileState = tuple[int, int]
"""A file's modification time in nanoseconds and its size: equal means "not changed"."""

type _HitKey = tuple[str, _FileState, str, bool, int]
"""What one per-file result depends on: the file, its state, the searched name, whether only
uses after a dot count, and the unit's own line if the file is the unit's (else 0)."""


@dataclass
class SearchMemo:
    """What a `SearchIndex` keeps between lookups, so that many lookups in a row are cheap.

    The honesty graph asks about many units at once, and again after every tool call. Without
    this, each lookup lists the files, reads all of them and tokenizes the ones that hold
    the name.

    Two kinds of memory:

    - **Per pass** (cleared by `begin`): the file list, each file's state and text, and each
      Python file's tokens. A pass is one row of lookups during which the caller accepts
      that a file changed meanwhile is read as it was at its first read.
    - **Across passes**: the result of searching one file for one name (`hits`). It is kept
      with the file's modification time and size, so a changed file is searched again and an
      unchanged one is not even read.

    A file changed without a new modification time or size is not noticed. That is the
    price; the index is used this way only for a view.
    """

    hits: dict[_HitKey, tuple[tuple[Place, ...], int]] = field(
        default_factory=dict[_HitKey, tuple[tuple[Place, ...], int]]
    )
    """Per file and name: the kept places and the number of hits left out. Bounded only at
    the start of a pass (`MAX_KEPT_HITS`)."""
    listed: tuple[list[str], str] | None = None
    """The file list of this pass with its problem text; None until it was listed."""
    states: dict[str, _FileState | None] = field(default_factory=dict[str, _FileState | None])
    """Per file of this pass its state; None for a file that is gone or cannot be asked."""
    texts: dict[str, str | None] = field(default_factory=dict[str, str | None])
    """Per file read in this pass what `SearchIndex._read` returned."""
    lexed: dict[str, _Lexed | None] = field(default_factory=dict[str, _Lexed | None])
    """Per Python file tokenized in this pass its tokens; None if it cannot be tokenized."""

    def begin(self) -> None:
        """Start a pass: forget the file list, the states, the texts and the tokens.

        The per-file results stay, unless there are `MAX_KEPT_HITS` of them: then they are
        forgotten too.
        """
        self.listed = None
        self.states = {}
        self.texts = {}
        self.lexed = {}
        if len(self.hits) >= MAX_KEPT_HITS:
            self.hits = {}

    def state(self, root: Path, name: str) -> _FileState | None:
        """Return a file's state, asked from the file system once per pass.

        Args:
            root: The project directory.
            name: The file, relative to it.

        Returns:
            (modification time in nanoseconds, size); None for a file that is gone or cannot
            be asked.
        """
        if name not in self.states:
            try:
                stat = (root / name).stat()
                self.states[name] = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                self.states[name] = None
        return self.states[name]


@dataclass
class SearchIndex:
    """A word search over the files of one project directory (see the module docstring)."""

    root: Path
    """The project directory."""
    same_language: bool = True
    """Read only files of the unit's own language (`LANGUAGES`). A unit in a file of no listed
    language is searched for in every file. False reads every file for every unit."""
    memo: SearchMemo | None = None
    """What to keep between lookups; None keeps nothing, so every lookup reads the files as
    they are at that moment."""
    nested: Sequence[str] = ()
    """Directories below `root`, relative to it, that are checkouts of their own (git
    worktrees). Nothing in them is read: their code is not this checkout's."""
    left_out: Callable[[str, bool], bool] | None = None
    """Says whether a file, relative to `root`, is left out of the search; None leaves none
    out. A session passes what its honesty checks leave out (`HonestyState.left_out`), so
    that the rule lives in one place. The second argument is True when the file comes from
    git's list of tracked and untracked files that git does not ignore (`git ls-files
    --cached --others --exclude-standard`). The caller then need not ask git whether it
    ignores the file. The argument is False for a file of the walk."""

    async def referrers(self, unit: Unit) -> Referrers:
        """Find every place that holds the bare name of `unit`, in a worker thread.

        Side effects: those of `find`.

        Args:
            unit: The unit.

        Returns:
            As `find`.
        """
        return await anyio.to_thread.run_sync(self.find, unit)

    def find(self, unit: Unit) -> Referrers:
        """Find every place that holds the bare name of `unit`; blocks while it reads.

        Side effects: runs `git ls-files` in the project directory and reads its files.

        Args:
            unit: The unit.

        Returns:
            No confirmed referrer, every kept hit as unclear, and the number of hits left
            out. Not `complete` when the files could not be listed, more than `MAX_FILES`
            exist, or a file was too large or unreadable; `problem` then says which.
        """
        word = re.compile(rf"(?<![\w]){re.escape(unit.name)}(?![\w])")
        memo = self.memo
        if memo is None:
            files, problem = self._files()
        else:
            if memo.listed is None:
                memo.listed = self._files()
            files, problem = memo.listed
        unclear: list[Place] = []
        dismissed = 0
        skipped = 0
        own = language_of(unit.path)
        method = is_method(self.root, unit)
        for name in files:
            if self.same_language and own is not None and not name.endswith(own):
                continue
            member_only = method and name != unit.path and name.endswith((".py", ".pyi"))
            key: _HitKey | None = None
            if memo is not None:
                state = memo.state(self.root, name)
                if state is not None:
                    own_line = unit.line if name == unit.path else 0
                    key = (name, state, unit.name, member_only, own_line)
                    kept = memo.hits.get(key)
                    if kept is not None:
                        unclear.extend(kept[0])
                        dismissed += kept[1]
                        continue
            text = self._text(name)
            if text is None:
                skipped += 1
                continue
            places, left_out = self._search_file(name, text, unit, word, member_only)
            unclear.extend(places)
            dismissed += left_out
            if memo is not None and key is not None:
                memo.hits[key] = (tuple(places), left_out)
        if skipped:
            problem = f"{problem} {skipped} file(s) were too large or unreadable.".strip()
        return Referrers(
            unclear=tuple(unclear), dismissed=dismissed, complete=not problem, problem=problem
        )

    def naming(self, word: str, suffixes: tuple[str, ...]) -> tuple[dict[str, str], str]:
        """Read the files that hold a word, wherever in the file; blocks while it reads.

        For a caller that parses the files itself. `find` tells the comments and strings apart,
        which takes most of its time.

        Side effects: runs `git ls-files` in the project directory and reads its files.

        Args:
            word: The word.
            suffixes: How the names of the files end that are looked at.

        Returns:
            (file, relative to the project directory -> its text; "" or why some were not
            looked at).
        """
        files, problem = self._files()
        whole = re.compile(rf"(?<![\w]){re.escape(word)}(?![\w])")
        found: dict[str, str] = {}
        skipped = 0
        for name in files:
            if not name.endswith(suffixes):
                continue
            text = self._text(name)
            if text is None:
                skipped += 1
            elif word in text and whole.search(text):
                found[name] = text
        if skipped:
            problem = f"{problem} {skipped} file(s) were too large or unreadable.".strip()
        return found, problem

    def _text(self, name: str) -> str | None:
        """Read one file as `_read` does, once per pass if there is a memo.

        Args:
            name: The path relative to the project directory.

        Returns:
            What `_read` returns.
        """
        if self.memo is None:
            return self._read(name)
        if name not in self.memo.texts:
            self.memo.texts[name] = self._read(name)
        return self.memo.texts[name]

    def _search_file(
        self, name: str, text: str, unit: Unit, word: re.Pattern[str], member_only: bool
    ) -> tuple[list[Place], int]:
        """Search one file's text for the unit's bare name.

        The lines are numbered as Python's lexer and codalu number them (`code_lines`).

        Args:
            name: The file, relative to the project directory.
            text: Its text.
            unit: The unit.
            word: The pattern of the unit's name as a whole word.
            member_only: Whether only a use right after a dot counts in this file (a method,
                searched in another Python file).

        Returns:
            (the places that may refer to the unit; the number of hits left out: the unit's
            own definition line, hits in prose files, and in Python the hits in comments, in
            other strings and, with `member_only`, the bare ones).
        """
        if unit.name not in text:
            return [], 0
        if name.lower().endswith(PROSE_SUFFIXES):
            return [], sum(len(word.findall(line)) for line in text.splitlines())
        outside = None
        if name.endswith((".py", ".pyi")):
            if self.memo is None:
                lexed = _lex(text)
            else:
                if name not in self.memo.lexed:
                    self.memo.lexed[name] = _lex(text)
                lexed = self.memo.lexed[name]
            outside = None if lexed is None else _outside(lexed, unit.name, member_only)
        places: list[Place] = []
        left_out = 0
        for number, line in enumerate(code_lines(text), start=1):
            for found in word.finditer(line):
                if name == unit.path and number == unit.line:
                    left_out += 1
                elif outside is not None and (number, found.start()) in outside:
                    left_out += 1
                else:
                    shown = line.strip()[:PLACE_TEXT_CHARS]
                    places.append(Place(name, number, found.start(), shown))
        return places, left_out

    def _files(self) -> tuple[list[str], str]:
        """List the files to search, relative to the project directory.

        These are the checkout's files (`checkout_files`) without the files `left_out`
        names.

        Returns:
            (the paths, sorted; "" or the reason the list is not complete).
        """
        found = checkout_files(self.root, self.nested)
        if found.problem:
            return [], found.problem
        names = found.names
        if self.left_out is not None:
            names = [name for name in names if not self.left_out(name, found.by_git)]
        if len(names) > MAX_FILES:
            return names[:MAX_FILES], f"Only {MAX_FILES} of {len(names)} files were searched."
        return names, ""

    def _read(self, name: str) -> str | None:
        """Read one file of the project as text.

        Args:
            name: The path relative to the project directory.

        Returns:
            The text; "" for a file that is gone, a directory, a symbolic link or binary data
            (nothing to search); None for a file over `MAX_FILE_BYTES` or one that cannot be
            read.
        """
        path = self.root / name
        try:
            if path.is_symlink() or not path.is_file():
                return ""
            if path.stat().st_size > MAX_FILE_BYTES:
                return None
            data = path.read_bytes()
        except OSError:
            return None
        if b"\0" in data:
            return ""
        return data.decode("utf-8", errors="replace")


def is_method(root: Path, unit: Unit) -> bool:
    """Say whether a unit is a method of a class, by reading its Python file.

    Args:
        root: The project directory.
        unit: The unit.

    Returns:
        True if the unit's file is a Python file that parses, and the definition the unit's
        dotted name names is directly inside a class. False otherwise, also for a function
        nested in a function, which can be called by its bare name.
    """
    if not unit.path.endswith((".py", ".pyi")) or "." not in unit.qualname:
        return False
    try:
        tree = ast.parse((root / unit.path).read_text("utf-8", errors="replace"))
    except OSError, SyntaxError, ValueError:
        return False
    *parents, last = unit.qualname.split(".")
    scope: ast.AST = tree
    for part in parents:
        found = next(
            (
                node
                for node in getattr(scope, "body", [])
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == part
            ),
            None,
        )
        if found is None:
            return False
        scope = found
    return isinstance(scope, ast.ClassDef) and any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == last
        for node in scope.body
    )


def _not_code(source: str, name: str, member_only: bool = False) -> set[tuple[int, int]] | None:
    """Find the occurrences of `name` in a Python source that cannot refer to the unit.

    Always: the occurrences in a comment, and the ones in a string that is neither the name
    itself nor a dotted path ending with it. A string that is the name can be a reference
    (`getattr(x, "name")`, a path in a configuration), so it stays.

    With `member_only` also every occurrence in the code that does not come right after a
    dot: the bare word `name` cannot reach a method from another file.

    Args:
        source: The file's text.
        name: The bare name.
        member_only: Whether the unit is a method and the file is not the unit's own.

    Returns:
        (line, column) of each such occurrence, 1-based line and 0-based column; None if the
        text cannot be tokenized.
    """
    lexed = _lex(source)
    return None if lexed is None else _outside(lexed, name, member_only)


def _lex(source: str) -> _Lexed | None:
    """Tokenize a Python source once, for the searches of any number of names.

    Args:
        source: The file's text.

    Returns:
        The names in the code and the comments and strings; None if the text cannot be
        tokenized.
    """
    names: dict[str, list[tuple[tuple[int, int], bool]]] = {}
    texts: list[tuple[bool, str, tuple[int, int]]] = []
    previous = ""
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.NAME:
                names.setdefault(token.string, []).append((token.start, previous == "."))
            elif token.type == tokenize.COMMENT:
                texts.append((True, token.string, token.start))
            elif token.type in (tokenize.STRING, tokenize.FSTRING_MIDDLE):
                texts.append((False, token.string, token.start))
            if token.type not in (tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT):
                previous = token.string
    except tokenize.TokenError, SyntaxError, ValueError:
        return None
    return _Lexed(names, texts)


def _outside(lexed: _Lexed, name: str, member_only: bool) -> set[tuple[int, int]]:
    """Find the occurrences of `name` that cannot refer to the unit, as `_not_code` says.

    Args:
        lexed: The tokens of the file.
        name: The bare name.
        member_only: Whether the unit is a method and the file is not the unit's own.

    Returns:
        (line, column) of each such occurrence, 1-based line and 0-based column.
    """
    word = re.compile(rf"(?<![\w]){re.escape(name)}(?![\w])")
    found: set[tuple[int, int]] = set()
    if member_only:
        found.update(start for start, after_dot in lexed.names.get(name, ()) if not after_dot)
    for comment, text, (row, column) in lexed.texts:
        if name not in text:
            continue
        if not comment:
            # The text of an f-string has no quotes, so its first letters are no prefix.
            inner = re.sub(r"^[rbfuRBFU]*(?=[\"'])", "", text).strip("\"'")
            if inner == name or inner.endswith(f".{name}"):
                continue
        for offset, line in enumerate(text.split("\n")):
            base = column if offset == 0 else 0
            found.update((row + offset, base + hit.start()) for hit in word.finditer(line))
    return found
