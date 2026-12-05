"""The reference index per checkout, the lookup of language servers and their readiness.

The design is `agent/records/notes/honesty-per-checkout-design.md`, Part B. It carries out
rules 4, 8 and 9 of requirement 109:

- The code that uses a changed unit is looked for in the unit's own checkout only.
- A language server is found in the checkout's packages. A worktree also uses the main
  checkout's tools.
- A server dismisses a place only when its readiness rule says that it has read the
  project.

The readiness rules are tested with the scripted server `fake_lsp_server.py`. The
TypeScript cases at the end start a real server and are skipped where none is installed.
"""

import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from calu import doctor, preflight
from calu.config import Config, HonestyConfig
from calu.dependents import ContractChange, find_dependents
from calu.refindex import SearchIndex
from calu.refindex.combined import CombinedIndex
from calu.refindex.lsp import LspNavigator, kind_index
from calu.refindex.model import Place, Resolution, Unit
from calu.refindex.navigator import NavigatorIndex, in_import
from calu.refindex.servers import (
    KNOWN,
    ServerKind,
    find_server,
    forget_nested,
    kinds_for,
    missing_servers,
    nested_tool_folders,
    project_languages,
    unusable,
)
from tests.unit import test_honesty_session
from tests.unit.test_honesty_session import git, session_on

SERVER = Path(__file__).with_name("fake_lsp_server.py")

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: a repository with `src/parser.py`."""

USER = "from src.parser import fields\n\n\ndef main():\n    return fields('a,b')\n"
"""A file whose `main` uses `fields` of `src/parser.py`."""


@pytest.fixture(autouse=True)
def no_kept_folders() -> None:
    """Forget the package folders the server lookup remembers, before each test."""
    forget_nested()


def names(found: Any) -> set[str]:
    """Name the files of the places a search reported.

    Args:
        found: The `Referrers` of a search.

    Returns:
        The files of its unclear places.
    """
    return {place.path for place in found.unclear}


# ---------------------------------------------------------------- the word search


def test_the_search_reads_no_file_of_a_nested_worktree(repo: Path) -> None:
    """A worktree below a checkout is a checkout of its own (rule 4). The enclosing
    checkout's search does not read its files, also when git lists them as untracked files
    of the enclosing checkout. Creates files and a worktree in the test repository."""
    (repo / "use.py").write_text(USER, encoding="utf-8")
    git(repo, "worktree", "add", "-q", "-b", "b", ".claude/worktrees/b")
    (repo / ".claude" / "worktrees" / "b" / "use.py").write_text(USER, encoding="utf-8")
    # A directory that only looks like a worktree to the registry: plain files below it.
    copy = repo / "copies" / "c"
    copy.mkdir(parents=True)
    (copy / "use.py").write_text(USER, encoding="utf-8")
    unit = Unit("src/parser.py", "fields", 4)
    assert names(SearchIndex(repo).find(unit)) == {"use.py", "copies/c/use.py"}
    inside = SearchIndex(repo, nested=[".claude/worktrees/b", "copies/c"]).find(unit)
    assert names(inside) == {"use.py"}
    worktree = SearchIndex(repo / ".claude" / "worktrees" / "b").find(unit)
    assert names(worktree) == {"use.py"}


def test_without_git_the_search_stays_out_of_other_checkouts(tmp_path: Path) -> None:
    """Outside a git repository the directory is walked. A directory with its own `.git`
    below it is another repository or a worktree, and is not entered."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "parser.py").write_text("def fields(): ...\n", encoding="utf-8")
    (tmp_path / "use.py").write_text(USER, encoding="utf-8")
    other = tmp_path / "wt"
    other.mkdir()
    (other / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    (other / "use.py").write_text(USER, encoding="utf-8")
    found = SearchIndex(tmp_path).find(Unit("src/parser.py", "fields", 1))
    assert names(found) == {"use.py"}


def test_the_search_leaves_out_what_the_caller_leaves_out(repo: Path) -> None:
    """The search takes "is this file left out" from its caller and applies no rule of its
    own, so that the honesty exclusions live in one place."""
    (repo / "use.py").write_text(USER, encoding="utf-8")
    (repo / ".hidden").mkdir()
    (repo / ".hidden" / "use.py").write_text(USER, encoding="utf-8")
    unit = Unit("src/parser.py", "fields", 4)
    assert names(SearchIndex(repo).find(unit)) == {"use.py", ".hidden/use.py"}
    asked: list[str] = []

    def hidden(name: str) -> bool:
        """Leave out every path with a part that starts with a dot.

        Args:
            name: The file, relative to the repository.

        Returns:
            True for a hidden path.
        """
        asked.append(name)
        return any(part.startswith(".") for part in Path(name).parts)

    assert names(SearchIndex(repo, left_out=hidden).find(unit)) == {"use.py"}
    assert ".hidden/use.py" in asked


# ---------------------------------------------------------------- the session


@pytest.mark.anyio
async def test_the_users_of_a_changed_unit_come_from_its_own_checkout_only(
    repo: Path, tmp_path: Path
) -> None:
    """Three checkouts hold the same files: the main checkout, a worktree inside the
    project and one outside it. A unit that changed in one of them gets its users from that
    checkout alone. The same name in another checkout is no user (rule 4). Before, a
    worktree outside the project got no users at all: the search ran in the main checkout
    and a filter dropped every hit."""
    (repo / "use.py").write_text(USER, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "a user")
    outside = tmp_path / "outside"
    git(repo, "worktree", "add", "-q", "-b", "b", ".claude/worktrees/b")
    git(repo, "worktree", "add", "-q", "-b", "o", str(outside))
    session, _rec, _store = await session_on(repo, [], dependents=True, dependents_judge=False)
    session.checkouts.refresh()

    async def users(path: str) -> set[tuple[str, str]]:
        """Look up the users of `fields` changed in one file and return what was recorded.

        Args:
            path: `src/parser.py` of one checkout, as the session names it.

        Returns:
            (file, unit) of every unit to judge again, over all checkouts.
        """
        change = ContractChange(path, "fields", 4, "def fields(line):", "def fields(row):")
        assert await session._judge_dependents([change])
        return {
            (unit.path, unit.symbol)
            for state in session._states.values()
            for unit in state.recheck
            if unit.cause == change.cause
        }

    assert await users("src/parser.py") == {("use.py", "main")}
    assert await users(".claude/worktrees/b/src/parser.py") == {
        (".claude/worktrees/b/use.py", "main")
    }
    there = str(outside.resolve() / "src" / "parser.py")
    assert await users(there) == {(str(outside.resolve() / "use.py"), "main")}


@pytest.mark.anyio
async def test_a_session_keeps_one_language_server_per_checkout_and_bounds_them(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Navigators are kept by checkout root and language. A worktree's server runs in the
    worktree. The server of a checkout git no longer lists is stopped, and so is the one
    used longest ago when more than `LANGUAGE_SERVERS` would run. No server process is
    started: an index starts its server with its first question."""
    monkeypatch.setattr("calu.refindex.servers.shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr("calu.session.LANGUAGE_SERVERS", 2)
    git(repo, "worktree", "add", "-q", "-b", "b", ".claude/worktrees/b")
    session, _rec, _store = await session_on(repo, [], dependents_navigator_auto=True)
    session.checkouts.refresh()
    main = session._navigator_for("src/parser.py")
    inner = session._navigator_for(".claude/worktrees/b/src/parser.py")
    assert main is not None and inner is not None and main is not inner
    assert main.root == repo.resolve() and inner.root == (repo / ".claude/worktrees/b").resolve()
    assert session._navigator_for("src/other.py") is main
    assert session._checkout_path(".claude/worktrees/b/src/parser.py")[1] == "src/parser.py"

    rust = session._navigator_for("src/lib.rs")
    assert rust is not None and len(session._navigators) == 2
    # The worktree's server was used longest ago, so it was retired.
    assert (inner.root, "python") not in session._navigators
    assert isinstance(inner.navigator, LspNavigator)
    answer = inner.find(Unit("src/parser.py", "fields", 4))
    assert not answer.complete and "stopped for good" in answer.problem

    again = session._navigator_for(".claude/worktrees/b/src/parser.py")
    assert again is not None and again is not inner
    git(repo, "worktree", "remove", "--force", ".claude/worktrees/b")
    session.checkouts.refresh()
    session._navigator_for("src/parser.py")
    assert all(root == repo.resolve() for root, _language in session._navigators)


# ---------------------------------------------------------------- finding a server


def program(folder: Path, name: str) -> Path:
    """Create an empty file as a server's program.

    Args:
        folder: The tool folder; created if missing.
        name: The program's name.

    Returns:
        The file.
    """
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("", encoding="utf-8")
    return folder / name


def test_a_server_is_found_in_a_package_folder_of_the_checkout(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repository holds packages below its root, each with its own tools. The lookup goes
    a few levels down. It enters no hidden directory, no `node_modules` and no directory
    git ignores. Creates empty program files in the test repository."""
    monkeypatch.setattr(shutil, "which", lambda name: None)
    shell = next(kind for kind in KNOWN if kind.language == "shellscript")
    assert find_server((shell,), repo).command == ()
    program(repo / ".tools" / "node_modules" / ".bin", "bash-language-server")
    program(repo / "node_modules" / "pkg" / "node_modules" / ".bin", "bash-language-server")
    program(repo / "build" / "node_modules" / ".bin", "bash-language-server")
    forget_nested()
    assert nested_tool_folders(repo, shell.project_bins) == ()
    found = program(repo / "extensions" / "vscode" / "node_modules" / ".bin", shell.command[0])
    assert nested_tool_folders(repo, shell.project_bins) == ()  # remembered for a while
    forget_nested()
    assert nested_tool_folders(repo, shell.project_bins) == (found.parent,)
    located = find_server((shell,), repo)
    assert located.command == (str(found), "start") and located.own

    # The tools of the package a file lies in come before those of other packages.
    near = program(repo / "tools" / "lint" / "node_modules" / ".bin", shell.command[0])
    forget_nested()
    assert find_server((shell,), repo, near="tools/lint/run.sh").command[0] == str(near)
    assert find_server((shell,), repo, near="extensions/vscode/x.sh").command[0] == str(found)


def test_a_worktree_falls_back_to_the_main_checkouts_tools(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worktree usually has no `.venv` and no `node_modules`. The server is then taken
    from the main checkout's tool folders. A server in the worktree itself comes first."""
    monkeypatch.setattr(shutil, "which", lambda name: None)
    git(repo, "worktree", "add", "-q", "-b", "b", ".claude/worktrees/b")
    worktree = repo / ".claude" / "worktrees" / "b"
    python = next(kind for kind in KNOWN if kind.language == "python")
    shared = program(repo / ".venv" / "bin", python.command[0])
    assert find_server((python,), worktree).command == ()
    located = find_server((python,), worktree, fallback=repo)
    assert located.command == (str(shared), "--stdio") and located.own
    own = program(worktree / ".venv" / "bin", python.command[0])
    assert find_server((python,), worktree, fallback=repo).command[0] == str(own)


def test_a_typescript_server_must_fit_the_projects_typescript(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Measured 2026-12-05: typescript-language-server cannot start without TypeScript's
    `tsserver.js`, which TypeScript 7 does not ship, and `tsc` is a language server from
    TypeScript 7 on. A program that cannot work is passed over with its reason, and the
    other server is used."""
    monkeypatch.setattr(shutil, "which", lambda name: None)
    kinds = kinds_for("src/a.ts", {})
    assert [kind.command[0] for kind in kinds] == ["typescript-language-server", "tsc"]
    modules = tmp_path / "node_modules"
    wrapper = program(modules / ".bin", "typescript-language-server")
    package = modules / "typescript"
    tsc = program(package / "bin", "tsc")
    (modules / ".bin" / "tsc").symlink_to(tsc)
    (package / "package.json").write_text('{"name": "typescript", "version": "7.0.2"}', "utf-8")

    seven = find_server(kinds, tmp_path)
    assert seven.command == (str(modules / ".bin" / "tsc"), "--lsp", "--stdio")
    assert seven.kind is not None and seven.kind.ready_rule == "tsgo"
    assert len(seven.skipped) == 1 and "tsserver.js" in seven.skipped[0]

    (package / "package.json").write_text('{"name": "typescript", "version": "5.9.3"}', "utf-8")
    program(package / "lib", "tsserver.js")
    five = find_server(kinds, tmp_path)
    assert five.command == (str(wrapper), "--stdio")
    assert five.kind is not None and five.kind.ready_rule == "tsserver"
    assert five.kind.init_options == {"tsserver": {"useSyntaxServer": "never"}}
    assert "from TypeScript 7 on" in unusable(kinds[1], modules / ".bin" / "tsc", tmp_path)

    # A configured command is used as written and keeps the rule of the server it names.
    named = kinds_for("a.ts", {".ts": ["/opt/ts/bin/tsc", "--lsp", "--stdio"]})
    assert len(named) == 1 and named[0].ready_rule == "tsgo" and named[0].needs == ""


# ---------------------------------------------------------------- readiness


def scripted(tmp_path: Path, rule: str, script: dict[str, Any]) -> NavigatorIndex:
    """Build an index on the scripted server, with one readiness rule.

    The project has `a.ts` with `decide` on line 1, and `b.ts`, whose line 1 imports it,
    whose line 2 calls it and whose line 3 calls something else of that name.

    Args:
        tmp_path: The test's temporary directory.
        rule: The readiness rule (`calu.refindex.servers.READY_RULES`).
        script: What the scripted server sends and answers.

    Returns:
        The index; the caller closes it.
    """
    root = tmp_path / "project"
    root.mkdir(parents=True)
    (root / "a.ts").write_text("export function decide() {}\n", "utf-8")
    (root / "b.ts").write_text(
        "import { decide } from './a';\ndecide();\nother.decide();\n", "utf-8"
    )
    (root / "c.ts").write_text("function decide() {}\n", "utf-8")
    plan = tmp_path / "script.json"
    plan.write_text(json.dumps(script), "utf-8")
    kind = ServerKind("typescript", (".ts",), ("unused",), ready_rule=rule)
    return kind_index(root, kind, (sys.executable, str(SERVER), str(plan)))


UNIT = Unit("a.ts", "decide", 1)
ELSEWHERE = {"definitions": {"b.ts:3": [["c.ts", 1, 9]], "b.ts:2": [["a.ts", 1, 16]]}}
"""The scripted answers: line 2 of `b.ts` means the unit, line 3 another definition."""


def begin(token: str) -> dict[str, Any]:
    """Build the scripted message that begins a work-done progress.

    Args:
        token: The progress token.

    Returns:
        The step for the script's "after" list.
    """
    return {"method": "$/progress", "params": {"token": token, "value": {"kind": "begin"}}}


def end(token: str) -> dict[str, Any]:
    """Build the scripted message that ends a work-done progress.

    Args:
        token: The progress token.

    Returns:
        The step for the script's "after" list.
    """
    return {"method": "$/progress", "params": {"token": token, "value": {"kind": "end"}}}


def test_a_server_without_a_rule_dismisses_nothing(tmp_path: Path) -> None:
    """A server calu knows nothing about is never ready. It confirms a use, and a place
    that it resolves elsewhere stays undecided (rule 9: such a place is a use to judge)."""
    with scripted(tmp_path, "", ELSEWHERE) as index:
        assert index.resolve_blocking(Place("b.ts", 3, 6), UNIT) is Resolution.UNKNOWN
        assert not index.navigator.ready


def test_typescripts_server_is_not_believed_while_it_loads_a_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule "tsserver". Measured: while typescript-language-server loads a project, it
    answers "where is this defined" with the import line of the asking file. So it is ready
    only after `$/typescriptVersion` and while no work-done progress is open. Here the
    progress stays open for the whole test, then the server is asked again after its end."""
    monkeypatch.setattr("calu.refindex.lsp.START_TIMEOUT_S", 0.5)
    version = {"method": "$/typescriptVersion", "params": {"version": "5.9.3"}}
    create = {"request": "window/workDoneProgress/create", "params": {"token": "t"}}
    script = {**ELSEWHERE, "after": [version, create, begin("t"), {"sleep": 2.0}, end("t")]}
    with scripted(tmp_path, "tsserver", script) as index:
        assert index.resolve_blocking(Place("b.ts", 3, 6), UNIT) is Resolution.UNKNOWN
        assert index.find(UNIT).problem.startswith("The code navigator did not report")
        client = index.navigator._client  # type: ignore[attr-defined]
        assert client.wait_until(lambda: index.navigator.ready, 10.0)
        assert index.resolve_blocking(Place("b.ts", 3, 6), UNIT) is Resolution.OTHER
        assert index.resolve_blocking(Place("b.ts", 2, 0), UNIT) is Resolution.UNIT
    with scripted(tmp_path / "second", "tsserver", ELSEWHERE) as silent:
        # No `$/typescriptVersion`: this is not the server the rule was measured with.
        assert silent.resolve_blocking(Place("b.ts", 3, 6), UNIT) is Resolution.UNKNOWN


def test_typescript_sevens_server_is_ready_unless_it_reports_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule "tsgo". Measured: `tsc --lsp` loads the project inside the request. It is ready
    from the start, and not while a work-done progress is open."""
    monkeypatch.setattr("calu.refindex.lsp.START_TIMEOUT_S", 0.5)
    with scripted(tmp_path, "tsgo", ELSEWHERE) as index:
        assert index.resolve_blocking(Place("b.ts", 3, 6), UNIT) is Resolution.OTHER
    script = {**ELSEWHERE, "after": [begin(1)]}  # type: ignore[arg-type]
    with scripted(tmp_path / "busy", "tsgo", script) as busy:
        busy.navigator.start()
        client = busy.navigator._client  # type: ignore[attr-defined]
        assert client.wait_until(lambda: client.progress_open() == 1, 10.0)
        assert busy.resolve_blocking(Place("b.ts", 3, 6), UNIT) is Resolution.UNKNOWN


def test_rust_analyzer_is_ready_when_its_status_says_quiescent_and_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule "rust-analyzer": the last `experimental/serverStatus` decides. A status that
    is not quiescent, or whose health is not "ok", leaves the server not ready."""
    monkeypatch.setattr("calu.refindex.lsp.START_TIMEOUT_S", 0.5)

    def status(quiescent: bool, health: str) -> dict[str, Any]:
        """Build a scripted status notification.

        Args:
            quiescent: Whether the server has no work left.
            health: "ok", "warning" or "error".

        Returns:
            The step for the script's "after" list.
        """
        params = {"quiescent": quiescent, "health": health}
        return {"method": "experimental/serverStatus", "params": params}

    loading = {**ELSEWHERE, "after": [status(False, "ok")]}
    with scripted(tmp_path / "loading", "rust-analyzer", loading) as index:
        assert index.resolve_blocking(Place("b.ts", 3, 6), UNIT) is Resolution.UNKNOWN
    warned = {**ELSEWHERE, "after": [status(True, "warning")]}
    with scripted(tmp_path / "warned", "rust-analyzer", warned) as index:
        assert index.resolve_blocking(Place("b.ts", 3, 6), UNIT) is Resolution.UNKNOWN
    done = {**ELSEWHERE, "after": [status(False, "ok"), {"sleep": 0.2}, status(True, "ok")]}
    with scripted(tmp_path / "done", "rust-analyzer", done) as index:
        assert index.resolve_blocking(Place("b.ts", 3, 6), UNIT) is Resolution.OTHER


def test_jdtls_is_ready_after_service_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule "jdtls": the notification `language/status` of type "ServiceReady" came, also
    when other status messages followed it, and no work-done progress is open."""
    monkeypatch.setattr("calu.refindex.lsp.START_TIMEOUT_S", 0.5)

    def status(kind: str) -> dict[str, Any]:
        """Build a scripted `language/status` notification.

        Args:
            kind: Its type.

        Returns:
            The step for the script's "after" list.
        """
        return {"method": "language/status", "params": {"type": kind, "message": ""}}

    starting = {**ELSEWHERE, "after": [status("Starting")]}
    with scripted(tmp_path / "starting", "jdtls", starting) as index:
        assert index.resolve_blocking(Place("b.ts", 3, 6), UNIT) is Resolution.UNKNOWN
    ready = {**ELSEWHERE, "after": [status("Starting"), status("ServiceReady"), status("Message")]}
    with scripted(tmp_path / "ready", "jdtls", ready) as index:
        assert index.resolve_blocking(Place("b.ts", 3, 6), UNIT) is Resolution.OTHER


def test_the_general_rule_waits_for_the_end_of_reported_work_and_a_quiet_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule "progress" (clangd, kotlin-language-server, csharp-ls). The server is ready
    when at least one work-done progress ended, none is open and none began for a while.
    A server that reports no work is not waited for long, and stays not ready."""
    monkeypatch.setattr("calu.refindex.lsp.FIRST_PROGRESS_S", 0.3)
    monkeypatch.setattr("calu.refindex.lsp.QUIET_S", 0.4)
    monkeypatch.setattr("calu.refindex.lsp.START_TIMEOUT_S", 10.0)
    with scripted(tmp_path / "silent", "progress", ELSEWHERE) as index:
        assert index.resolve_blocking(Place("b.ts", 3, 6), UNIT) is Resolution.UNKNOWN
    stages = [begin("load"), end("load"), {"sleep": 0.1}, begin("index"), {"sleep": 0.3}]
    with scripted(tmp_path / "staged", "progress", {**ELSEWHERE, "after": stages}) as index:
        # The second stage began inside the quiet time and never ends.
        monkeypatch.setattr("calu.refindex.lsp.START_TIMEOUT_S", 1.0)
        assert index.resolve_blocking(Place("b.ts", 3, 6), UNIT) is Resolution.UNKNOWN
    monkeypatch.setattr("calu.refindex.lsp.START_TIMEOUT_S", 10.0)
    done = [*stages, end("index")]
    with scripted(tmp_path / "done", "progress", {**ELSEWHERE, "after": done}) as index:
        assert index.resolve_blocking(Place("b.ts", 3, 6), UNIT) is Resolution.OTHER


def test_an_import_line_as_the_definition_decides_nothing(tmp_path: Path) -> None:
    """A server that cannot follow an import answers "defined at the import statement of
    this file". That says nothing about the unit, so the place stays undecided."""
    script = {"definitions": {"b.ts:2": [["b.ts", 1, 9]]}}
    with scripted(tmp_path, "tsgo", script) as index:
        assert index.resolve_blocking(Place("b.ts", 2, 0), UNIT) is Resolution.UNKNOWN
    root = tmp_path / "texts"
    root.mkdir()
    (root / "m.ts").write_text(
        "import {\n  decide,\n  other,\n} from './a';\nexport function decide2() {}\n"
        "const { x } = require('./a');\nexport { decide } from './a';\n",
        "utf-8",
    )
    assert [in_import(root, "m.ts", line) for line in range(1, 8)] == [
        True,
        True,
        True,
        True,
        False,
        True,
        True,
    ]
    assert not in_import(root, "m.ts", 99) and not in_import(root, "gone.ts", 1)


def test_a_declaration_and_a_definition_are_the_same_unit(tmp_path: Path) -> None:
    """C and C++: a use resolves to the definition in the source file, and the unit may be
    named by its declaration in the header. The navigator is asked at the unit's own name
    for the lines that are the unit. A use that resolves to one of them means the unit."""
    script = {
        "capabilities": {"declarationProvider": True},
        # At the unit's own name (`a.ts` line 1) the server names the other line of it.
        "definitions": {"a.ts:1": [["c.ts", 1, 9]], "b.ts:2": [["c.ts", 1, 9]]},
        "declarations": {"b.ts:3": [["a.ts", 1, 16]]},
    }
    with scripted(tmp_path, "tsgo", script) as index:
        assert index.resolve_blocking(Place("b.ts", 2, 0), UNIT) is Resolution.UNIT
        assert index.resolve_blocking(Place("b.ts", 3, 6), UNIT) is Resolution.UNIT


# ---------------------------------------------------------------- doctor and the warning


def languages_repo(root: Path) -> None:
    """Create a git repository with TypeScript, Python and Go files, and commit nothing.

    Args:
        root: The directory; it must exist.
    """
    git(root, "init", "-q", "-b", "main")
    for name in ("web/a.ts", "web/b.tsx", "web/c.js", "tool.py", "main.go", "README.md"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("", encoding="utf-8")


def test_doctor_names_each_language_without_a_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`calu doctor <directory>` reports the server of each language the project has
    files of, among the languages of rule 8, whatever the settings say. It says so when no
    server is installed, when an installed one cannot work, and when one cannot start.
    Go has no entry: it is not one of those languages."""
    monkeypatch.setattr(shutil, "which", lambda name: None)
    languages_repo(tmp_path)
    assert project_languages(tmp_path) == {"typescript": 3, "python": 1}
    assert [language for language, _count, _found in missing_servers(tmp_path)] == [
        "typescript",
        "python",
    ]
    started: list[tuple[str, ...]] = []

    def start(command: Any, root: Path, own_bin: Path | None) -> str:
        """Stand in for the trial start of a server.

        Args:
            command: The server's command line.
            root: The project directory.
            own_bin: The tool folder of the project the program lies in.

        Returns:
            "" for Python's server, a failure for any other.
        """
        started.append(tuple(command))
        return "" if "basedpyright" in command[0] else "initialize: it said no"

    found = doctor.language_server_findings(tmp_path, start)
    assert [(f.name, f.ok) for f in found] == [
        ("language server (TypeScript and JavaScript)", False),
        ("language server (Python)", False),
    ]
    assert "3 file(s), no usable server found" in found[0].detail
    assert "TypeScript 7" in found[0].advice and started == []

    # A wrapper without TypeScript's tsserver.js is installed and cannot work.
    program(tmp_path / "web" / "node_modules" / ".bin", "typescript-language-server")
    server = program(tmp_path / ".venv" / "bin", "basedpyright-langserver")
    (tmp_path / ".gitignore").write_text(".venv/\nnode_modules/\n", encoding="utf-8")
    forget_nested()
    monkeypatch.setattr("calu.refindex.launch.sandbox_problem", lambda root: "")
    found = doctor.language_server_findings(tmp_path, start)
    assert not found[0].ok and "passed over" in found[0].detail
    assert "tsserver.js" in found[0].detail
    assert found[1].ok and f"`{server} --stdio` starts" in found[1].detail

    # One that is installed and cannot start is named plainly.
    package = tmp_path / "web" / "node_modules" / "typescript"
    program(package / "lib", "tsserver.js")
    found = doctor.language_server_findings(tmp_path, start)
    assert not found[0].ok
    assert "is installed but cannot start: initialize: it said no" in found[0].detail

    # Without a sandbox a session starts no server from the project's own folders.
    monkeypatch.setattr("calu.refindex.launch.sandbox_problem", lambda root: "no bwrap")
    found = doctor.language_server_findings(tmp_path, start)
    assert not found[1].ok and "without a sandbox (no bwrap)" in found[1].detail
    assert doctor.language_server_findings(tmp_path / "web" / "node_modules") == []


def test_doctor_starts_a_server_for_real_and_reports_its_refusal(tmp_path: Path) -> None:
    """The trial start sends `initialize` to the real program. A program that answers
    passes. One that ends without an answer is reported with the reason."""
    plan = tmp_path / "script.json"
    plan.write_text("{}", "utf-8")
    good = (sys.executable, str(SERVER), str(plan))
    assert doctor.server_start_problem(good, tmp_path, None) == ""
    bad = (sys.executable, "-c", "raise SystemExit(3)")
    assert "ended" in doctor.server_start_problem(bad, tmp_path, None)


def test_the_start_warns_about_languages_without_a_server_only_for_the_unit_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start-up warning names each language with files and no server. It is given
    only when honesty is on, `honesty.judging` is "units" and calu looks for the servers
    itself. A language with a configured server is not named."""
    monkeypatch.setattr(shutil, "which", lambda name: None)
    languages_repo(tmp_path)

    def said(**honesty: Any) -> list[str]:
        """Return the warning for one honesty configuration.

        Args:
            honesty: Fields of `HonestyConfig`.

        Returns:
            The warnings.
        """
        config = Config(honesty=HonestyConfig(**honesty))
        return preflight.language_server_warnings(config, tmp_path)

    warned = said(mode="enforce", judging="units")
    assert len(warned) == 1
    assert "TypeScript and JavaScript: 3 file(s), no language server" in warned[0]
    assert "Python: 1 file(s)" in warned[0] and "Go" not in warned[0]
    assert said(mode="off", judging="units") == []
    assert said(mode="enforce", judging="edits") == []
    assert said(mode="enforce", judging="units", dependents_navigator_auto=False) == []
    named = said(mode="track", judging="units", language_servers={".ts": ["my-ts"]})
    assert "Python" in named[0] and "TypeScript" not in named[0]
    assert preflight.language_server_warnings(Config(), None) == []


# ---------------------------------------------------------------- a real TypeScript server

EXTENSION = Path(__file__).resolve().parents[2] / "extensions" / "vscode"
"""calu's VSCode extension, whose development dependencies hold a TypeScript server."""

MAIN_TS = """export function decide(x: number): boolean {
  return x > 1;
}

function hidden(): number {
  return 1;
}

export class Host {
  private secret(): number {
    return hidden();
  }
  handle(): number {
    return this.secret();
  }
}
"""

USER_TS = """import { decide, Host } from './main';

// decide is mentioned in a comment, and so is secret
const kind = { type: 'decide', other: 'hidden' };
export function run(): boolean {
  const host = new Host();
  host.handle();
  return decide(2) && kind.type !== '';
}
"""

OTHER_TS = """function hidden(): string {
  return 'other';
}
class Box {
  secret(): string {
    return hidden();
  }
}
export const box = new Box().secret();
"""


def real_typescript(root: Path) -> NavigatorIndex | None:
    """Build an index on the TypeScript server of calu's VSCode extension, if it works.

    Args:
        root: The project the server is started in.

    Returns:
        The index on the first server `find_server` accepts there (TypeScript 7's
        `tsc --lsp`, or typescript-language-server next to a TypeScript with
        `tsserver.js`); None if none is installed or the one found does not answer
        `initialize`.
    """
    found = find_server(kinds_for("a.ts", {}), EXTENSION)
    if not found.command or found.kind is None:
        return None
    if doctor.server_start_problem(found.command, root, None):
        return None
    return kind_index(root, found.kind, found.command)


@pytest.fixture
def typescript(tmp_path: Path) -> Any:
    """A small TypeScript project with a real language server on it.

    Skips the test when no working TypeScript server is installed in `extensions/vscode`.

    Args:
        tmp_path: The test's temporary directory.

    Yields:
        (the project directory, the index on the server).
    """
    root = tmp_path / "ts"
    (root / "src").mkdir(parents=True)
    (root / "tsconfig.json").write_text(
        '{"compilerOptions": {"module": "commonjs", "strict": true}, "include": ["src/**/*.ts"]}',
        "utf-8",
    )
    (root / "src" / "main.ts").write_text(MAIN_TS, "utf-8")
    (root / "src" / "user.ts").write_text(USER_TS, "utf-8")
    (root / "src" / "other.ts").write_text(OTHER_TS, "utf-8")
    index = real_typescript(root)
    if index is None:
        pytest.skip("no working TypeScript language server in extensions/vscode")
    with index:
        yield root, index


@pytest.mark.anyio
async def test_a_real_typescript_server_sorts_out_what_only_shares_a_name(
    typescript: tuple[Path, NavigatorIndex],
) -> None:
    """The scenario of the design's section 4, with a real server and no model. The word
    search reports every occurrence of a name. The server is asked at once.

    - `hidden` is not exported. The function of that name in `other.ts` and its call there
      are dismissed: the server resolves them to another definition.
    - `secret` is a private method of `Host`. The method of that name of `Box` and its call
      are dismissed in the same way.
    - `decide` is called in `run`, which the server confirms.
    - A name in a comment or in a string is a place no server resolves. The search applies
      no text rule to TypeScript, so such a place stays unclear: a use to be judged, by the
      reference judge or the review of its unit (rule 9). No model runs here.
    """
    root, server = typescript
    index = CombinedIndex(SearchIndex(root), server)

    async def places(name: str, line: int) -> tuple[set[tuple[str, int]], set[tuple[str, int]]]:
        """Ask the combined index for the places that use a unit of `src/main.ts`.

        Args:
            name: The unit's dotted name.
            line: The line of its definition.

        Returns:
            ((file, line) of the confirmed places, (file, line) of the unclear ones).
        """
        answer = await index.referrers(Unit("src/main.ts", name, line))
        return (
            {(place.path, place.line) for place in answer.referrers},
            {(place.path, place.line) for place in answer.unclear},
        )

    confirmed, unclear = await places("hidden", 5)
    assert confirmed == {("src/main.ts", 11)}
    assert unclear == {("src/user.ts", 4)}  # the string 'hidden'

    confirmed, unclear = await places("Host.secret", 10)
    assert confirmed == {("src/main.ts", 14)}
    assert unclear == {("src/user.ts", 3)}  # the comment

    confirmed, unclear = await places("decide", 1)
    assert confirmed == {("src/user.ts", 1), ("src/user.ts", 8)}
    assert unclear == {("src/user.ts", 3), ("src/user.ts", 4)}  # the comment, the string

    change = ContractChange("src/main.ts", "hidden", 5, "before", "after")
    found = await find_dependents(index, root, change)
    assert ("src/main.ts", "Host.secret") in found.units
    assert not any(path == "src/other.ts" for path, _unit in found.units)


def test_a_real_typescript_server_answers_about_calus_extension_at_once() -> None:
    """The server of `extensions/vscode` is started on the extension itself and asked
    right after its start, as a session asks. `isRunning` of `src/shared/question.ts` is
    used by other files of the extension, and the server confirms such a use."""
    index = real_typescript(EXTENSION)
    if index is None:
        pytest.skip("no working TypeScript language server in extensions/vscode")
    lines = (EXTENSION / "src/shared/question.ts").read_text("utf-8").splitlines()
    line = next(n for n, text in enumerate(lines, 1) if "export function isRunning" in text)
    with index:
        answer = index.find(Unit("src/shared/question.ts", "isRunning", line))
    assert answer.complete, answer.problem
    assert any(place.path != "src/shared/question.ts" for place in answer.referrers)
