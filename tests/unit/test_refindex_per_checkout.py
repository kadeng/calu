"""The word search per checkout, the lookup of language servers and their readiness.

The design is `45923e43:agent/records/notes/honesty-per-checkout-design.md`, Part B. Of requirement
109 these rules are tested here:

- The code that uses a changed unit is looked for in the unit's own checkout only.
- A language server is found in the checkout's packages. A worktree also uses the main
  checkout's tools.
- A server is ready only when its readiness rule says that it has read the project.

No session starts a language server at present (`calu.refindex.lsp`). The lookup and the
readiness rules are kept with their tests. The readiness rules are tested with the
scripted server `fake_lsp_server.py`.
"""

import json
import shutil
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from calu.dependents import ContractChange
from calu.refindex import SearchIndex
from calu.refindex.lsp import LspNavigator, Position, kind_navigator
from calu.refindex.model import Unit
from calu.refindex.servers import (
    KNOWN,
    ServerKind,
    find_server,
    forget_nested,
    kinds_for,
    nested_tool_folders,
    unusable,
)
from calu.session import dependents as session_dependents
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
    """Name the files of the unclear places a search reported.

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
    asked: list[tuple[str, bool]] = []

    def hidden(name: str, listed: bool) -> bool:
        """Leave out every path with a part that starts with a dot.

        Args:
            name: The file, relative to the repository.
            listed: Whether git's list of files holds it.

        Returns:
            True for a hidden path.
        """
        asked.append((name, listed))
        return any(part.startswith(".") for part in Path(name).parts)

    assert names(SearchIndex(repo, left_out=hidden).find(unit)) == {"use.py"}
    assert (".hidden/use.py", True) in asked, "a file of git's list is passed as listed"


# ---------------------------------------------------------------- the session


@pytest.mark.anyio
async def test_the_users_of_a_changed_unit_come_from_its_own_checkout_only(
    repo: Path, tmp_path: Path
) -> None:
    """Three checkouts hold the same files: the main checkout, a worktree inside the
    project and one outside it. A unit that changed in one of them gets its users from that
    checkout alone. The same name in another checkout is no user (rule 4). Before, a
    worktree outside the project got no users at all. The search ran in the main checkout,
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
        assert await session_dependents._judge_dependents(session, [change])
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
async def test_the_word_search_of_a_checkout_asks_git_about_no_listed_file(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The test covers B4 of `45923e43:agent/records/notes/review-honesty-per-checkout.md`.

    The session's word search takes its files from git's list of files git does not ignore.
    So with `honesty.exclude_ignored` on, it asks git about none of them and runs no
    `git check-ignore` per file. A hidden file of the list is still left out, and an ignored
    file is not in the list at all."""
    from calu import honesty as honesty_module

    for number in range(5):
        (repo / f"use{number}.py").write_text(USER, encoding="utf-8")
    (repo / ".hidden").mkdir()
    (repo / ".hidden" / "use.py").write_text(USER, encoding="utf-8")
    (repo / "build").mkdir()
    (repo / "build" / "use.py").write_text(USER, encoding="utf-8")
    session, _rec, _store = await session_on(repo, [])
    session.checkouts.refresh()
    asked: list[list[str]] = []
    real = honesty_module.IGNORED.ignored

    def counted(root: Path, paths: Any) -> set[str]:
        """Record the paths git is asked about, then ask it.

        Args:
            root: The checkout.
            paths: The paths.

        Returns:
            What git says.
        """
        found = list(paths)
        asked.append(found)
        return real(root, found)

    monkeypatch.setattr(honesty_module.IGNORED, "ignored", counted)
    search = session_dependents._search_index(session, session.checkouts.main)  # pyright: ignore[reportPrivateUsage]
    found = search.find(Unit("src/parser.py", "fields", 4))
    assert names(found) == {f"use{number}.py" for number in range(5)}
    assert [paths for paths in asked if paths] == [], "git was asked about listed files"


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


def scripted(tmp_path: Path, rule: str, script: dict[str, Any]) -> LspNavigator:
    """Build a navigator on the scripted server, with one readiness rule.

    The project has three files. `a.ts` has `decide` on line 1. Line 1 of `b.ts` imports
    it, line 2 calls it, and line 3 calls something else of that name. `c.ts` defines
    another `decide`.

    Args:
        tmp_path: The test's temporary directory.
        rule: The readiness rule (`calu.refindex.servers.READY_RULES`).
        script: What the scripted server sends and answers.

    Returns:
        The navigator on the directory `project` of `tmp_path`, not started; the caller
        closes it.
    """
    root = tmp_path / "project"
    root.mkdir(parents=True)
    files = {
        "a.ts": "export function decide() {}\n",
        "b.ts": "import { decide } from './a';\ndecide();\nother.decide();\n",
        "c.ts": "function decide() {}\n",
    }
    for name, text in files.items():
        (root / name).write_text(text, "utf-8")
    plan = tmp_path / "script.json"
    plan.write_text(json.dumps(script), "utf-8")
    kind = ServerKind("typescript", (".ts",), ("unused",), ready_rule=rule)
    return kind_navigator(root, kind, (sys.executable, str(SERVER), str(plan)))


def answer_counts(navigator: LspNavigator) -> bool:
    """Ask one question as a careful caller does, and say whether its answer counts.

    `LspNavigator.ready` is about one moment. A server can be ready for an instant between
    two of its messages. So a caller that relies on an answer asks whether the server is
    ready before the question and again after the answer.

    Side effects: starts the scripted server if it does not run, waits as
    `LspNavigator.start` does, and asks for one definition.

    Args:
        navigator: The navigator.

    Returns:
        True if the server was ready before the question and after the answer.
    """
    navigator.start()
    before = navigator.ready
    navigator.definitions(Position("b.ts", 3, 6))
    return before and navigator.ready


ELSEWHERE = {"definitions": {"b.ts:3": [["c.ts", 1, 9]], "b.ts:2": [["a.ts", 1, 16]]}}
"""The scripted answers: line 2 of `b.ts` means `decide` of `a.ts`, line 3 the one of
`c.ts`."""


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


def test_a_server_without_a_rule_is_never_ready(tmp_path: Path) -> None:
    """A server calu knows nothing about is never ready. It still answers a question, so
    only `ready` tells its caller that the answer proves nothing."""
    with closing(scripted(tmp_path, "", ELSEWHERE)) as navigator:
        assert not answer_counts(navigator)
        assert navigator.definitions(Position("b.ts", 3, 6)) == [Position("c.ts", 1, 9)]
        assert not navigator.ready


def test_typescripts_server_is_not_ready_while_it_loads_a_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule "tsserver". Measured: while typescript-language-server loads a project, it
    answers "where is this defined" with the import line of the asking file. So it is ready
    only after `$/typescriptVersion` and while no work-done progress is open. Here the
    progress stays open for 2 s: the server is not ready after its start, and ready when
    the progress ended."""
    monkeypatch.setattr("calu.refindex.lsp.START_TIMEOUT_S", 0.5)
    version = {"method": "$/typescriptVersion", "params": {"version": "5.9.3"}}
    create = {"request": "window/workDoneProgress/create", "params": {"token": "t"}}
    script = {**ELSEWHERE, "after": [version, create, begin("t"), {"sleep": 2.0}, end("t")]}
    with closing(scripted(tmp_path, "tsserver", script)) as navigator:
        assert not answer_counts(navigator)
        client = navigator._client  # pyright: ignore[reportPrivateUsage]
        assert client is not None
        assert client.wait_until(lambda: navigator.ready, 10.0)
        assert answer_counts(navigator)
    with closing(scripted(tmp_path / "second", "tsserver", ELSEWHERE)) as silent:
        # No `$/typescriptVersion`: this is not the server the rule was measured with.
        assert not answer_counts(silent)


def test_typescript_sevens_server_is_ready_unless_it_reports_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule "tsgo". Measured: `tsc --lsp` loads the project inside the request. It is ready
    from the start, and not while a work-done progress is open."""
    monkeypatch.setattr("calu.refindex.lsp.START_TIMEOUT_S", 0.5)
    with closing(scripted(tmp_path, "tsgo", ELSEWHERE)) as navigator:
        assert answer_counts(navigator)
    script = {**ELSEWHERE, "after": [begin("1")]}
    with closing(scripted(tmp_path / "busy", "tsgo", script)) as busy:
        busy.start()
        client = busy._client  # pyright: ignore[reportPrivateUsage]
        assert client is not None
        assert client.wait_until(lambda: client.progress_open() == 1, 10.0)
        assert not answer_counts(busy)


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
    with closing(scripted(tmp_path / "loading", "rust-analyzer", loading)) as navigator:
        assert not answer_counts(navigator)
    warned = {**ELSEWHERE, "after": [status(True, "warning")]}
    with closing(scripted(tmp_path / "warned", "rust-analyzer", warned)) as navigator:
        assert not answer_counts(navigator)
    done = {**ELSEWHERE, "after": [status(False, "ok"), {"sleep": 0.2}, status(True, "ok")]}
    with closing(scripted(tmp_path / "done", "rust-analyzer", done)) as navigator:
        assert answer_counts(navigator)


def test_jdtls_is_ready_after_service_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule "jdtls": the notification `language/status` of type "ServiceReady" came, also
    when other status messages followed it, and no work-done progress is open. The last
    case opens a progress after "ServiceReady": the server is not ready until it ends."""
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
    with closing(scripted(tmp_path / "starting", "jdtls", starting)) as navigator:
        assert not answer_counts(navigator)
    ready = {**ELSEWHERE, "after": [status("Starting"), status("ServiceReady"), status("Message")]}
    with closing(scripted(tmp_path / "ready", "jdtls", ready)) as navigator:
        assert answer_counts(navigator)
    # After "ServiceReady" a work-done progress opens and ends 2 s later.
    create = {"request": "window/workDoneProgress/create", "params": {"token": "t"}}
    work = [status("ServiceReady"), create, begin("t"), {"sleep": 2.0}, end("t")]
    with closing(
        scripted(tmp_path / "working", "jdtls", {**ELSEWHERE, "after": work})
    ) as navigator:
        assert not answer_counts(navigator)
        client = navigator._client  # pyright: ignore[reportPrivateUsage]
        assert client is not None
        assert client.seen("language/status:ServiceReady") and client.progress_open() == 1
        assert client.wait_until(lambda: navigator.ready, 10.0)
        assert answer_counts(navigator)


def test_the_general_rule_waits_for_the_end_of_reported_work_and_a_quiet_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule "progress" (clangd, kotlin-language-server, csharp-ls). The server is ready
    when at least one work-done progress ended, none is open and none began for a while.
    A server that reports no work is not waited for long, and stays not ready."""
    monkeypatch.setattr("calu.refindex.lsp.FIRST_PROGRESS_S", 0.3)
    monkeypatch.setattr("calu.refindex.lsp.QUIET_S", 0.4)
    monkeypatch.setattr("calu.refindex.lsp.START_TIMEOUT_S", 10.0)
    with closing(scripted(tmp_path / "silent", "progress", ELSEWHERE)) as navigator:
        started = time.monotonic()
        assert not answer_counts(navigator)
        # Far below `START_TIMEOUT_S`: only `FIRST_PROGRESS_S` is waited for.
        assert time.monotonic() - started < 5.0
    stages = [begin("load"), end("load"), {"sleep": 0.1}, begin("index"), {"sleep": 0.3}]
    staged = {**ELSEWHERE, "after": stages}
    with closing(scripted(tmp_path / "staged", "progress", staged)) as navigator:
        # The second stage began inside the quiet time and never ends.
        monkeypatch.setattr("calu.refindex.lsp.START_TIMEOUT_S", 1.0)
        assert not answer_counts(navigator)
    monkeypatch.setattr("calu.refindex.lsp.START_TIMEOUT_S", 10.0)
    done = {**ELSEWHERE, "after": [*stages, end("index")]}
    with closing(scripted(tmp_path / "done", "progress", done)) as navigator:
        assert answer_counts(navigator)
