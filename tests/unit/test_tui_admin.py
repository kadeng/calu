"""The checkers screen, code honesty and the git program of the full-screen client.

What the client changes in the database (a checker's instructions, `honesty.mode`) goes
through `calu.tui.adminaccess.AdminAccess`, which `FakeAdmin` replaces here. The program
`f4` starts goes through `CaluApp.run_program`; the tests set `which` and `environ` for it.
No test reads this machine's credential store. The only program of this machine that a test
starts is git: `describe_commit` runs `git log` in an empty temporary directory.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import anyio
import pytest

pytest.importorskip("textual")

from calu import admin, herd, logins
from calu.credentials import CredentialStore, KdfParams
from calu.db.target import Target
from calu.tui import adminaccess, gittool
from calu.tui.actions import Actions
from calu.tui.adminaccess import CREDENTIAL, AdminFailed, PasswordNeeded, StoreAdmin, weakens
from calu.tui.app import describe_commit, worktree_directory
from calu.tui.connection import Link
from calu.tui.fake import FakeAdmin, FakeSession, fake_connector
from calu.tui.model import SessionModel, honesty_from
from calu.tui.screens.checkers import CheckersScreen
from calu.tui.screens.confirm import ConfirmScreen
from calu.tui.screens.password import PasswordScreen
from calu.tui.screens.text import TextScreen
from tests.unit.test_tui_app import Running, running

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    """Run the tests of this file on asyncio, the loop Textual uses."""
    return "asyncio"


def installed(*names: str) -> gittool.Which:
    """Build a `which` that finds exactly the named programs."""
    return lambda name: f"/usr/bin/{name}" if name in names else None


async def command(run: Running, line: str) -> None:
    """Type a slash command and press Enter."""
    await run.type(line)
    await run.press("enter")
    await run.pilot.pause()


# ------------------------------------------------------------------ the git program, pure


def test_the_git_program_is_chosen_by_environment_then_setting_then_what_is_installed() -> None:
    which = installed("gitui", "lazygit", "tig", "git")
    assert gittool.choose({"CALU_GIT_TOOL": "tig status"}, "lazygit", which) == gittool.GitTool(
        ("tig", "status"), "CALU_GIT_TOOL"
    )
    assert gittool.choose({}, "lazygit", which) == gittool.GitTool(("lazygit",), "tui.toml")
    assert gittool.choose({}, "", which) == gittool.GitTool(("gitui",), "installed")
    # gitui is the default (the owner's decision): another program counts only when it is
    # configured. Without gitui nothing is started in its place, not even git itself: the
    # client offers to install gitui.
    nothing = gittool.choose({}, "", installed("lazygit", "tig", "git"))
    assert isinstance(nothing, gittool.Missing) and nothing.offer_install


def test_a_configured_program_that_is_missing_is_named_and_nothing_else_is_tried() -> None:
    missing = gittool.choose({"CALU_GIT_TOOL": "lazygit"}, "", installed("gitui", "git"))
    assert missing == gittool.Missing("CALU_GIT_TOOL names lazygit, which is not installed")
    broken = gittool.choose({}, "gitui 'x", installed("gitui"))
    assert isinstance(broken, gittool.Missing) and "tui.toml is no command line" in broken.reason
    # A configuration that cannot be used is an error to fix, not a reason to offer gitui.
    assert isinstance(missing, gittool.Missing) and not missing.offer_install
    assert not broken.offer_install
    assert gittool.choose({}, "", installed()) == gittool.Missing(
        "no terminal git program is installed", offer_install=True
    )


@pytest.mark.parametrize(
    ("manager", "command", "runnable"),
    [
        ("pacman", "sudo pacman -S gitui", False),
        ("zypper", "sudo zypper install gitui", False),
        ("cargo", "cargo install gitui --locked", True),
    ],
)
def test_the_install_command_fits_the_package_manager(
    manager: str, command: str, runnable: bool
) -> None:
    plan = gittool.install_plan(installed(manager))
    assert (plan.command, plan.manager, plan.runnable) == (command, manager, runnable)
    assert plan.runnable == ("sudo" not in plan.command), "a command with sudo is only shown"


def test_without_a_package_manager_the_release_page_is_named() -> None:
    plan = gittool.install_plan(installed())
    assert plan.manager == "release" and not plan.runnable and gittool.RELEASES in plan.command


def test_the_install_offer_prefers_a_command_the_client_may_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """gitui is offered with a command that needs no administrator rights where one exists."""
    monkeypatch.setattr(gittool.platform, "system", lambda: "Linux")
    monkeypatch.setattr(gittool.platform, "machine", lambda: "x86_64")
    assert gittool.install_plan(installed("brew", "curl", "tar", "sh")).command == (
        "brew install gitui"
    )
    plan = gittool.install_plan(installed("apt", "curl", "tar", "sh"))
    assert plan.runnable and "sudo" not in plan.command
    assert "releases/latest/download/gitui-linux-x86_64.tar.gz" in plan.command
    assert str(gittool.local_bin()) in plan.command and str(gittool.local_bin()) in plan.note
    # Another system, or an architecture gitui has no archive for: the package manager's way.
    monkeypatch.setattr(gittool.platform, "machine", lambda: "riscv64")
    assert gittool.install_plan(installed("pacman", "curl", "tar", "sh")).command == (
        "sudo pacman -S gitui"
    )
    # Debian and Ubuntu carry no package: there the page of the release binaries is named.
    assert gittool.RELEASES in gittool.install_plan(installed("apt", "curl", "tar", "sh")).command
    # After that install the program is found although ~/.local/bin is not on the PATH.
    local = str(gittool.local_bin() / "gitui")
    assert gittool.choose({}, "", installed(local, "git")) == gittool.GitTool((local,), "installed")


def test_the_git_program_needs_the_project_directory_on_this_machine(tmp_path: Path) -> None:
    assert gittool.usable_directory(str(tmp_path)) is None
    said = gittool.usable_directory("/work/nowhere")
    assert said is not None and "needs a terminal on the session's machine" in said


def test_a_commit_is_described_only_where_the_repository_is(tmp_path: Path) -> None:
    assert describe_commit("/work/nowhere", "HEAD") == ""
    assert describe_commit(str(tmp_path), "HEAD") == "", "a directory without a repository"


# ------------------------------------------------------------------ honesty state, pure


def test_todays_honesty_event_carries_mode_and_marks_only() -> None:
    model = SessionModel()
    model.apply(
        "honesty.update",
        {"seq": 1, "mode": "track", "marks": [{"id": 3, "path": "a.py", "reason": "r"}]},
    )
    assert model.honesty_mode == "track" and [mark.id for mark in model.marks] == [3]
    assert not model.honesty.reported and model.honesty.baseline == ""


def test_the_coming_honesty_event_is_read_field_by_field() -> None:
    state = honesty_from(
        {
            "mode": "enforce",
            "marks": [],
            "baseline": {"commit_id": "4f2a9c1d07aa", "source": "review", "subject": "Fix"},
            "unreviewed": ["a.py", "b.py"],
            "unreviewed_count": 5,
            "review_required": True,
            "review_running": False,
        }
    )
    assert state.reported and state.baseline == "4f2a9c1d07aa" and state.baseline_source == "review"
    assert state.unreviewed == ["a.py", "b.py"] and state.unreviewed_count == 5
    assert state.review_required and not state.review_running


def test_other_spellings_and_wrong_types_do_not_break_the_honesty_state() -> None:
    nested = honesty_from(
        {"honesty": {"baseline": "abc123", "unreviewed": {"everything": True, "problem": "p"}}}
    )
    assert (
        nested.baseline == "abc123" and nested.unreviewed_all and nested.unreviewed_problem == "p"
    )
    flat = honesty_from({"honesty_baseline": None, "honesty_unreviewed": ["x"]})
    assert flat.reported and flat.baseline == "" and flat.unreviewed_count == 1
    odd = honesty_from({"baseline": 7, "unreviewed": "all", "review_required": "yes"})
    assert odd.reported and odd.baseline == "" and odd.unreviewed == [] and not odd.review_required


def test_a_mode_change_weakens_only_downwards() -> None:
    assert weakens("enforce", "track") and weakens("enforce", "off") and weakens("track", "off")
    assert not weakens("off", "track") and not weakens("track", "enforce")
    assert not weakens("enforce", "enforce") and not weakens("other", "off")


# ------------------------------------------------------------------ the credential, pure


def store_at(path: Path) -> CredentialStore:
    """Return a credential store with cheap key derivation."""
    return CredentialStore(path, KdfParams(time_cost=1, memory_cost=8, parallelism=1))


async def test_without_the_user_login_nothing_is_changed(tmp_path: Path) -> None:
    access = StoreAdmin(store_at(tmp_path / "c.json"))
    assert CREDENTIAL == logins.USER
    assert access.problem() == adminaccess.NO_CREDENTIAL and not access.needs_password()
    with pytest.raises(AdminFailed) as missing:
        await access.save_instructions("command", "text", None)
    assert str(missing.value) == adminaccess.NO_CREDENTIAL
    with pytest.raises(AdminFailed, match="one of off, track, enforce"):
        await access.set_honesty_mode("strict", None, None)


def test_a_store_file_that_cannot_be_read_is_a_problem_and_not_an_error(tmp_path: Path) -> None:
    """A directory at the file's place fails for every user, root included."""
    (tmp_path / "c.json").mkdir()
    access = StoreAdmin(store_at(tmp_path / "c.json"))
    problem = access.problem()
    assert problem is not None and problem.startswith("the credential store cannot be read: ")
    assert access.sessions_problem() == problem
    assert access.needs_password() is False


async def test_a_protected_user_login_needs_the_right_password(tmp_path: Path) -> None:
    """A wrong and a blank password are refused with the words of `calu.logins.refused`;
    nothing connects, because the store does not open."""
    store = store_at(tmp_path / "c.json")
    store.save(CREDENTIAL, "postgresql://calu_admin@127.0.0.1:1/calu", "secret")
    access = StoreAdmin(store)
    assert access.problem() is None and access.needs_password()
    with pytest.raises(PasswordNeeded, match="needs the calu user password"):
        await access.save_instructions("command", "text", None)
    with pytest.raises(PasswordNeeded) as wrong:
        await access.save_instructions("command", "text", "other")
    assert str(wrong.value) == logins.refused(blank=False)
    with pytest.raises(PasswordNeeded) as blank:
        await access.save_instructions("command", "text", "")
    assert str(blank.value) == logins.refused(blank=True)


async def test_a_stored_login_the_database_refuses_is_called_outdated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The entry is stored without a password, so it opens without asking; the database's
    refusal means the stored login is outdated (`calu.logins.outdated`), not that the user
    typed a wrong password."""
    import psycopg

    url = "postgresql://calu_admin@db/calu"
    store = store_at(tmp_path / "c.json")
    store.save(CREDENTIAL, url, None)

    async def refusing(url: Any) -> Any:
        """Refuse the login as PostgreSQL does after the password was changed."""
        raise psycopg.OperationalError('password authentication failed for user "calu_admin"')

    monkeypatch.setattr(adminaccess, "connect", refusing)
    with pytest.raises(AdminFailed) as refused:
        await StoreAdmin(store).set_honesty_mode("track", None, None)
    assert not isinstance(refused.value, PasswordNeeded)
    assert str(refused.value) == logins.outdated(Target.parse(url).place)


async def test_instructions_and_mode_are_stored_with_the_user_login_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stored `user` login is used without narrowing its role (D265): the connection runs
    no statement of its own before the work."""
    store = store_at(tmp_path / "c.json")
    store.save(CREDENTIAL, "postgresql://calu_admin@db/calu", None)
    calls: list[tuple[Any, ...]] = []

    class Conn:
        """A connection that only closes; a statement on it would fail the test."""

        autocommit = True

        async def close(self) -> None:
            """Record the close."""
            calls.append(("close",))

    async def connect(url: Any) -> Conn:
        """Record the connection string."""
        calls.append(("connect", bytes(url).decode()))
        return Conn()

    async def instructions(db: Any, name: str) -> str:
        """Know one checker."""
        if name != "command":
            raise admin.AdminError(f"no checker named {name!r}")
        return "old"

    async def checkers(db: Any) -> list[admin.CheckerRow]:
        """List the one checker at version 12."""
        return [admin.CheckerRow("command", "command", "m", 1, 1, 1, True, 12)]

    async def set_checker(db: Any, name: str, instructions_text: str) -> admin.CheckerRow:
        """Record the new text."""
        calls.append(("set_checker", name, instructions_text))
        return admin.CheckerRow(name, "command", "m", 1, 1, 1, True, 13)

    async def settings(db: Any, project: str | None = None) -> dict[str, Any]:
        """One project sets the mode itself."""
        return {"honesty": {"mode": "track"}} if project == "own" else {}

    async def set_setting(db: Any, key: str, value: Any, project: str | None = None) -> dict:
        """Record the setting."""
        calls.append(("set_setting", key, value, project))
        return {}

    monkeypatch.setattr(adminaccess, "connect", connect)
    monkeypatch.setattr(admin, "instructions", instructions)
    monkeypatch.setattr(admin, "set_checker", set_checker)
    monkeypatch.setattr(admin, "checkers", checkers)
    monkeypatch.setattr(admin, "settings", settings)
    monkeypatch.setattr(admin, "set_setting", set_setting)
    access = StoreAdmin(store)

    saved = await access.save_instructions("command", "new text", None)
    assert (saved.name, saved.version) == ("command", 13)
    assert calls == [
        ("connect", "postgresql://calu_admin@db/calu"),
        ("set_checker", "command", "new text"),
        ("close",),
    ]
    with pytest.raises(AdminFailed, match="no checker named 'nope'"):
        await access.save_instructions("nope", "x", None)
    with pytest.raises(
        AdminFailed, match="changed meanwhile to version 12: the text stays in the editor"
    ):
        await access.save_instructions("command", "newer text", None, base_version=11)
    assert ("set_checker", "command", "newer text") not in calls, "the other change is kept"
    assert (await access.save_instructions("command", "newer text", None, 12)).version == 13
    calls.clear()

    assert (await access.set_honesty_mode("enforce", "myproject", None)).scope == "global"
    assert (await access.set_honesty_mode("off", "own", None)).scope == "project own"
    assert [call for call in calls if call[0] == "set_setting"] == [
        ("set_setting", "honesty.mode", "enforce", None),
        ("set_setting", "honesty.mode", "off", "own"),
    ]


# ------------------------------------------------------------------ requests


async def test_trust_and_review_requests_and_a_session_without_them() -> None:
    session = FakeSession()
    model = SessionModel()
    link = Link(fake_connector(session), model, lambda change: None, lambda: 0.0)
    actions = Actions(link, model)

    async def ignore(method: str, params: dict[str, Any]) -> None:
        """Drop the events: this test reads the answers only."""

    async with fake_connector(session)(ignore, 0) as connection:
        link.connection = connection
        refused = await actions.trust()
        assert not refused.ok and refused.message == (
            "this session does not support it (honesty.trust)"
        )
        assert not (await actions.honesty_review()).ok
        session.honesty_requests = True
        assert (await actions.trust()).data == {
            "commit_id": "4f2a9c1d07",
            "recorded": True,
            "checkout": ".",
        }
        await actions.trust("main")
        await actions.trust_file("notes/plan.md")
        assert (await actions.honesty_review()).ok
    assert session.sent("honesty.trust")[-3:] == [{}, {"rev": "main"}, {"path": "notes/plan.md"}]
    assert session.sent("honesty.review")[-1] == {}


# ------------------------------------------------------------------ the checkers screen


async def test_the_checkers_screen_lists_the_checkers_and_their_instructions() -> None:
    async with running("simple_turn") as run:
        await command(run, "/checkers")
        screen = run.app.screen
        assert isinstance(screen, CheckersScreen)
        assert "> command" in screen.text and "v12" in screen.text and "v3 off" in screen.text
        assert "You judge one shell command before it runs." in screen.text
        assert "e edits the instructions" in screen.message
        await run.press("j")
        assert (screen.current or {})["name"] == "edit"
        assert "You judge one edit of a project file." in screen.text
        await run.press("escape")
        assert not isinstance(run.app.screen, CheckersScreen)


async def test_edited_instructions_are_saved_with_the_credential_and_not_by_the_session() -> None:
    async with running("simple_turn") as run:
        admin_access = run.app.admin
        assert isinstance(admin_access, FakeAdmin)
        await command(run, "/checkers")
        screen = run.app.screen
        assert isinstance(screen, CheckersScreen)
        await run.press("e")
        assert screen.editing and "ctrl+s" in str(screen.query_one("#checkers-keys").render())
        editor = screen.query_one("#checkers-editor")
        editor.insert("Never allow a force push.\n\n", (0, 0))  # type: ignore[attr-defined]
        await run.press("escape")
        assert screen.editing and "esc again drops the change" in screen.message
        await run.press("ctrl+s")
        await run.pilot.pause()
        assert not screen.editing
        assert screen.message.startswith("saved: command is now version 13")
        assert admin_access.saved[0][0] == "command"
        assert admin_access.saved[0][1].startswith("Never allow a force push.")
        assert "v13" in screen.text and "Never allow a force push." in screen.text
        methods = {method for method, _ in run.session.requests}
        assert not {name for name in methods if "checker" in name and name != "checkers.get"}


async def test_typing_or_a_failed_save_after_the_warning_makes_escape_warn_again() -> None:
    """One Escape drops the text only directly after the warning, which then still stands."""
    session = FakeSession()
    access = FakeAdmin(session)
    access.fail = "the database refused: permission denied"
    async with running("simple_turn", session=session, admin=access) as run:
        await command(run, "/checkers")
        screen = run.app.screen
        assert isinstance(screen, CheckersScreen)
        await run.press("e", "x", "escape")
        assert screen.editing and "esc again drops the change" in screen.message
        await run.press("y")
        assert screen.message == "editing the instructions of command"
        await run.press("escape")
        assert screen.editing and "esc again drops the change" in screen.message
        await run.press("ctrl+s")
        await run.pilot.pause()
        assert "not saved: " in screen.message
        await run.press("escape")
        assert screen.editing and "esc again drops the change" in screen.message
        await run.press("escape")
        assert not screen.editing


async def test_unchanged_and_empty_instructions_are_not_stored() -> None:
    async with running("simple_turn") as run:
        admin_access = run.app.admin
        assert isinstance(admin_access, FakeAdmin)
        await command(run, "/checkers")
        screen = run.app.screen
        assert isinstance(screen, CheckersScreen)
        await run.press("e", "alt+s")
        assert screen.message == "unchanged; nothing was stored" and screen.editing
        screen.query_one("#checkers-editor").load_text("  ")  # type: ignore[attr-defined]
        await run.press("ctrl+s")
        assert screen.message == "the instructions must not be empty"
        await run.press("escape", "escape")
        assert not screen.editing and admin_access.saved == []


async def test_saving_asks_for_the_password_until_it_is_right() -> None:
    session = FakeSession()
    access = FakeAdmin(session, password="secret")
    async with running("simple_turn", session=session, admin=access) as run:
        await command(run, "/checkers")
        screen = run.app.screen
        assert isinstance(screen, CheckersScreen)
        await run.press("e")
        screen.query_one("#checkers-editor").load_text("New rules.")  # type: ignore[attr-defined]
        await run.press("ctrl+s")
        assert isinstance(run.app.screen, PasswordScreen)
        await run.press("x", "enter")
        await run.pilot.pause()
        again = run.app.screen
        assert isinstance(again, PasswordScreen) and again.problem == logins.refused(False)
        assert access.saved == []
        await run.press(*"secret", "enter")
        await run.pilot.pause()
        assert access.saved == [("command", "New rules.")]
        assert run.app.screen is screen and "version 13" in screen.message


async def test_a_refused_save_keeps_the_editor_and_its_text() -> None:
    session = FakeSession()
    access = FakeAdmin(session)
    access.fail = "the database refused: permission denied"
    async with running("simple_turn", session=session, admin=access) as run:
        await command(run, "/checkers")
        screen = run.app.screen
        assert isinstance(screen, CheckersScreen)
        await run.press("e")
        editor = screen.query_one("#checkers-editor")
        editor.load_text("New rules.")  # type: ignore[attr-defined]
        await run.press("ctrl+s")
        await run.pilot.pause()
        assert screen.editing and "not saved: the database refused" in screen.message
        assert editor.text == "New rules."  # type: ignore[attr-defined]


async def test_without_the_credential_the_checkers_screen_only_reads() -> None:
    session = FakeSession()
    async with running(
        "simple_turn", session=session, admin=FakeAdmin(session, credential=False)
    ) as run:
        await command(run, "/checkers")
        screen = run.app.screen
        assert isinstance(screen, CheckersScreen)
        assert "read-only here" in screen.message and "calu checker edit command" in screen.message
        assert "e edit" not in str(screen.query_one("#checkers-keys").render())
        await run.press("e")
        assert not screen.editing
        assert "calu checker edit command" in screen.message and "calu web" in screen.message


async def test_a_session_that_refuses_the_checkers_says_so() -> None:
    async with running("simple_turn") as run:
        run.session.fail["checkers.get"] = "the database is not reachable"
        await command(run, "/checkers")
        screen = run.app.screen
        assert isinstance(screen, CheckersScreen)
        assert screen.message == "the database is not reachable" and screen.current is None


# ------------------------------------------------------------------ honesty in the app

STATE = {
    "baseline": "4f2a9c1d07aa",
    "baseline_source": "user",
    "unreviewed": ["src/gate.py", "notes/plan.md"],
    "unreviewed_count": 2,
    "unreviewed_all": False,
    "review_required": False,
    "review_running": False,
    "clean": False,
}
"""The honesty fields of a session that certifies commits."""

MARK = {"id": 4, "path": "src/gate.py", "symbol": "judge_step", "reason": "the docstring is old"}
"""One open mark."""


async def test_the_honesty_page_shows_mode_baseline_and_what_is_not_clean() -> None:
    async with running("simple_turn") as run:
        await run.session.emit("honesty.update", {"mode": "enforce", "marks": [MARK], **STATE})
        await run.pilot.pause()
        panel_text = run.line("panel-lines")
        assert "baseline 4f2a9c1d · by user" in panel_text
        assert "2 unreviewed files" in panel_text
        await command(run, "/honesty")
        page = run.app.screen
        assert isinstance(page, TextScreen)
        for expected in (
            "mode      enforce · code runs and is committed only while the state is clean",
            "state     not clean",
            "baseline  4f2a9c1d07 · trusted by user",
            "MARKED (1)",
            "src/gate.py:judge_step",
            "the docstring is old",
            "UNREVIEWED (2)",
            "  notes/plan.md",
            "/trust [worktree] [commit or branch]",
        ):
            assert expected in page.text
        await run.session.emit(
            "honesty.update",
            {"mode": "enforce", "marks": [], **STATE, "unreviewed": [], "unreviewed_count": 0},
        )
        await run.pilot.pause()
        assert "state     clean" in page.text, "the open page follows the session"
        assert "every changed file was verified" in page.text


async def test_the_honesty_page_of_todays_session_says_what_is_not_reported() -> None:
    async with running("simple_turn") as run:
        await run.session.emit("honesty.update", {"mode": "track", "marks": [MARK]})
        await run.pilot.pause()
        await command(run, "/honesty")
        page = run.app.screen
        assert isinstance(page, TextScreen)
        assert "state     1 open marks" in page.text
        assert "this session reports marks only" in page.text and "UNREVIEWED" not in page.text


async def test_trust_asks_names_the_commit_and_only_y_certifies() -> None:
    async with running("simple_turn") as run:
        run.session.honesty_requests = True
        await run.session.emit("honesty.update", {"mode": "track", "marks": []})
        run.app.describe_commit = lambda workspace, rev: "HEAD = 4f2a9c1 Rename the helper"
        await command(run, "/trust")
        box = run.app.screen
        assert isinstance(box, ConfirmScreen) and box.title_text == "Certify this commit as honest?"
        assert box.consequences[0] == "HEAD = 4f2a9c1 Rename the helper", "never cut"
        await run.press("enter")
        assert run.session.sent("honesty.trust") == []
        assert "nothing was certified" in run.line("composer-head")
        await command(run, "/trust")
        await run.press("y")
        await run.pilot.pause()
        assert run.session.sent("honesty.trust") == [{}]
        assert "trusted: 4f2a9c1d07 (main checkout) is certified as honest" in run.line(
            "composer-head"
        )
        assert "baseline 4f2a9c1d · by user" in run.line("panel-lines")


async def test_trust_of_a_branch_a_file_and_a_review() -> None:
    async with running("simple_turn") as run:
        run.session.honesty_requests = True
        await command(run, "/trust release")
        box = run.app.screen
        assert isinstance(box, ConfirmScreen) and box.consequences[0] == "release"
        await run.press("y")
        await run.pilot.pause()
        await command(run, "/trust-file")
        assert "usage: /trust-file <path>" in run.line("composer-head")
        await command(run, "/trust-file notes/plan.md")
        box = run.app.screen
        assert isinstance(box, ConfirmScreen) and box.consequences[0] == "notes/plan.md"
        await run.press("n")
        await command(run, "/trust-file notes/plan.md")
        await run.press("y")
        await run.pilot.pause()
        await command(run, "/honesty-review")
        assert run.session.sent("honesty.trust") == [{"rev": "release"}, {"path": "notes/plan.md"}]
        assert run.session.sent("honesty.review") == [{}]
        assert "the honesty review ran" in run.line("composer-head")


async def test_trust_in_a_worktree_completes_its_name_and_names_the_checkout() -> None:
    """D252: `/trust <worktree> <ref>` resolves in that worktree; Tab completes the names the
    session sent in `honesty.update`, and the answer names the checkout."""
    async with running("simple_turn") as run:
        run.session.honesty_requests = True
        run.session.honesty_extra = {"worktrees": ["agent-a1b2", "wta"]}
        await run.session.emit(
            "honesty.update", {"mode": "track", "marks": [], "worktrees": ["agent-a1b2", "wta"]}
        )
        await run.pilot.pause()
        assert run.app.model.honesty.worktrees == ["agent-a1b2", "wta"]
        run.app.composer.set_text("/trust ag")
        await run.press("tab")
        assert run.app.composer.text == "/trust agent-a1b2"
        run.app.composer.set_text("")
        seen: list[tuple[str, str]] = []

        def described(workspace: str, rev: str) -> str:
            seen.append((workspace, rev))
            return "4f2a9c1 Add the helper"

        run.app.describe_commit = described
        await command(run, "/trust agent-a1b2 HEAD")
        box = run.app.screen
        assert isinstance(box, ConfirmScreen)
        assert box.consequences[0] == "4f2a9c1 Add the helper in worktree agent-a1b2"
        assert seen[-1][0].endswith("/.claude/worktrees/agent-a1b2") and seen[-1][1] == "HEAD"
        await run.press("y")
        await run.pilot.pause()
        assert run.session.sent("honesty.trust") == [{"rev": "HEAD", "checkout": "agent-a1b2"}]
        assert "trusted: 4f2a9c1d07 (worktree agent-a1b2) is certified" in run.line("composer-head")
        await command(run, "/trust a b c")
        assert "usage: /trust [worktree] [commit or branch]" in run.line("composer-head")


def test_a_worktree_name_without_a_slash_finds_the_checkout_in_either_place(
    tmp_path: Path,
) -> None:
    """A plain directory of the project is no checkout, and `.claude/worktrees` goes first."""
    project = str(tmp_path)
    usual = tmp_path / ".claude" / "worktrees" / "wt"
    direct = tmp_path / "wt"
    direct.mkdir()
    assert worktree_directory(project, "wt") == str(usual)
    (direct / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    assert worktree_directory(project, "wt") == str(direct)
    usual.mkdir(parents=True)
    assert worktree_directory(project, "wt") == str(usual)


async def test_trust_of_an_outside_worktree_by_its_path_and_a_path_with_a_space() -> None:
    """Scenario SG7 of 45923e43:agent/ui-test/scenarios/11-scripted-gaps.md: the full-screen client.

    calu's reason offers `/trust /tmp/x/out HEAD` for a worktree outside the project.
    After a yes the client sends that worktree and `HEAD`. For a path with a space the
    reason offers no `/trust` command (pinned in `test_honesty_per_checkout.py`, not
    here). A person who types `/trust /tmp/x/my out HEAD` anyway gets the usage line.
    The client asks no question and sends nothing. The usage line does not name the space
    as the cause."""
    async with running("simple_turn") as run:
        run.session.honesty_requests = True
        run.app.describe_commit = lambda workspace, rev: ""
        await command(run, "/trust /tmp/x/out HEAD")
        box = run.app.screen
        assert isinstance(box, ConfirmScreen)
        assert box.consequences[0] == "HEAD in worktree /tmp/x/out"
        await run.press("y")
        await run.pilot.pause()
        assert run.session.sent("honesty.trust") == [{"rev": "HEAD", "checkout": "/tmp/x/out"}]
        await command(run, "/trust /tmp/x/my out HEAD")
        assert not isinstance(run.app.screen, ConfirmScreen)
        assert "usage: /trust [worktree] [commit or branch]" in run.line("composer-head")
        assert len(run.session.sent("honesty.trust")) == 1


async def test_the_stop_of_a_review_is_sent_and_its_answer_shown() -> None:
    """`/honesty-review-stop` sends `honesty.review.stop`; the scripted session runs no review."""
    async with running("simple_turn") as run:
        await command(run, "/honesty-review-stop")
        await run.pilot.pause()
        assert run.session.sent("honesty.review.stop") == [{}]
        assert "no honesty review is running" in run.line("composer-head")


async def test_a_session_without_certification_says_so() -> None:
    async with running("simple_turn") as run:
        await command(run, "/trust")
        box = run.app.screen
        assert isinstance(box, ConfirmScreen) and box.consequences[0] == "HEAD"
        await run.press("y")
        await run.pilot.pause()
        assert "/trust: this session does not support it" in run.line("composer-head")
        await command(run, "/honesty-review")
        assert "this session does not support it" in run.line("composer-head")


async def test_a_stricter_mode_is_stored_at_once_and_a_weaker_one_after_a_yes() -> None:
    async with running("simple_turn") as run:
        access = run.app.admin
        assert isinstance(access, FakeAdmin)
        await command(run, "/honesty strict")
        assert "usage: /honesty [off | track | enforce-commit | enforce]" in run.line(
            "composer-head"
        )
        await command(run, "/honesty enforce")
        assert access.modes == [("enforce", "myproject")]
        assert "honesty.mode is now enforce (global setting)" in run.line("composer-head")
        assert run.app.model.honesty_mode == "enforce", "announced by the session"
        await command(run, "/honesty enforce")
        assert "honesty.mode is enforce already" in run.line("composer-head")

        await command(run, "/honesty track")
        question = run.app.screen
        assert isinstance(question, ConfirmScreen)
        assert question.title_text == "Change honesty.mode from enforce to track?"
        await run.press("enter")
        assert access.modes == [("enforce", "myproject")], "Enter is no"
        assert "honesty.mode stays enforce" in run.line("composer-head")
        await command(run, "/honesty off")
        await run.press("y")
        await run.pilot.pause()
        assert access.modes[-1] == ("off", "myproject") and run.app.model.honesty_mode == "off"


async def test_the_mode_needs_the_credential_and_its_password() -> None:
    session = FakeSession()
    async with running(
        "simple_turn", session=session, admin=FakeAdmin(session, credential=False)
    ) as run:
        await command(run, "/honesty track")
        head = run.line("composer-head")
        assert "not changed here; use: calu config set honesty.mode track" in head
    session = FakeSession()
    access = FakeAdmin(session, password="secret")
    async with running("simple_turn", session=session, admin=access) as run:
        await command(run, "/honesty track")
        assert isinstance(run.app.screen, PasswordScreen)
        await run.press("escape")
        assert access.modes == [] and "no password given" in run.line("composer-head")
        await command(run, "/honesty track")
        await run.press(*"secret", "enter")
        await run.pilot.pause()
        assert access.modes == [("track", "myproject")]


async def test_a_cancelled_or_wrong_password_says_what_was_not_done() -> None:
    """`_with_admin` (here through `/rename`): Escape at the prompt flashes the failure with
    "no password given"; a wrong password asks again with `calu.logins.refused`."""
    session = FakeSession()
    access = FakeAdmin(session, password="secret")
    async with running("simple_turn", session=session, admin=access) as run:
        await command(run, "/rename payments")
        assert isinstance(run.app.screen, PasswordScreen)
        await run.press("escape")
        await run.pilot.pause()
        assert run.app.message == "the name was not stored: no password given"
        assert access.renamed == []
        await command(run, "/rename payments")
        await run.press("x", "enter")
        await run.pilot.pause()
        again = run.app.screen
        assert isinstance(again, PasswordScreen) and again.problem == logins.refused(False)
        await run.press(*"secret", "enter")
        await run.pilot.pause()
        assert access.renamed == [(session.calu_session_id, "payments")]


# ------------------------------------------------------------------ f4


class Programs:
    """Records the programs the app starts instead of starting them."""

    def __init__(self, code: int = 0) -> None:
        """Start with no program run."""
        self.runs: list[tuple[tuple[str, ...], str]] = []
        self.code = code
        self.after: Any = None

    def __call__(self, argv: Sequence[str], cwd: str) -> int:
        """Record one start."""
        self.runs.append((tuple(argv), cwd))
        if self.after is not None:
            self.after()
        return self.code


async def test_f4_starts_the_installed_git_program_in_the_project_directory(
    tmp_path: Path,
) -> None:
    async with running("simple_turn", session=FakeSession(workspace=str(tmp_path))) as run:
        programs = Programs()
        run.app.run_program = programs
        run.app.which = installed("gitui", "tig", "git")
        assert "f4 git" in run.line("footer")
        await run.press("f4")
        assert programs.runs == [(("gitui",), str(tmp_path))]
        assert "back from gitui" in run.line("composer-head")
        run.app.environ = {"CALU_GIT_TOOL": "tig status"}
        await command(run, "/git")
        assert programs.runs[-1] == (("tig", "status"), str(tmp_path))
        run.app.environ = {"CALU_GIT_TOOL": "lazygit"}
        await run.press("f4")
        assert len(programs.runs) == 2
        assert "CALU_GIT_TOOL names lazygit, which is not installed" in run.line("composer-head")


async def test_f4_needs_the_project_directory_on_this_machine() -> None:
    async with running("simple_turn") as run:
        programs = Programs()
        run.app.run_program = programs
        run.app.which = installed("gitui", "git")
        await run.press("f4")
        assert programs.runs == []
        assert "needs a terminal on the session's machine" in run.line("composer-head")


async def test_without_a_git_program_the_install_command_is_shown_and_never_run_with_sudo(
    tmp_path: Path,
) -> None:
    async with running("simple_turn", session=FakeSession(workspace=str(tmp_path))) as run:
        programs = Programs()
        run.app.run_program = programs
        run.app.which = installed("git", "pacman")
        await run.press("f4")
        notice = run.app.screen
        assert isinstance(notice, ConfirmScreen) and notice.notice
        assert notice.command == "sudo pacman -S gitui", "on a line of its own"
        assert len(notice.consequences) == 1, "one sentence, the rest is in the help"
        assert "calu runs no command with sudo" in notice.footnote
        assert "CALU_GIT_TOOL" in notice.footnote
        await run.press("c")
        assert notice.copied and run.app.screen is notice, "c copies the command"
        await run.press("y")
        assert run.app.screen is notice and programs.runs == [], "y runs nothing here"
        await run.press("enter")
        assert not isinstance(run.app.screen, ConfirmScreen)
        assert programs.runs == [], "nothing is started in gitui's place"
        # Every f4 offers it again: there is nothing else it could open.
        await run.press("f4")
        assert isinstance(run.app.screen, ConfirmScreen) and programs.runs == []
        await run.press("escape")
        # With gitui there, f4 starts it as it is and asks git nothing first.
        run.app.which = installed("gitui", "git")
        await run.press("f4")
        assert [argv for argv, _ in programs.runs] == [("gitui",)]
        assert "back from gitui" in run.line("composer-head")


async def test_an_install_without_sudo_runs_only_after_a_yes(tmp_path: Path) -> None:
    async with running("simple_turn", session=FakeSession(workspace=str(tmp_path))) as run:
        programs = Programs()
        run.app.run_program = programs
        run.app.which = installed("git", "brew")
        await run.press("f4")
        question = run.app.screen
        assert isinstance(question, ConfirmScreen) and not question.notice
        await run.press("n")
        assert programs.runs == [], "no: no install, and nothing in gitui's place"

    async with running("simple_turn", session=FakeSession(workspace=str(tmp_path))) as run:
        programs = Programs()
        run.app.run_program = programs
        run.app.which = installed("git", "brew")
        app = run.app

        def now_installed() -> None:
            """After the install command, gitui is on the path."""
            app.which = installed("git", "brew", "gitui")

        programs.after = now_installed
        await run.press("f4", "y")
        assert programs.runs == [
            (("brew", "install", "gitui"), str(tmp_path)),
            (("gitui",), str(tmp_path)),
        ]


async def test_a_failed_install_is_reported_and_nothing_else_starts(tmp_path: Path) -> None:
    async with running("simple_turn", session=FakeSession(workspace=str(tmp_path))) as run:
        programs = Programs(code=1)
        run.app.run_program = programs
        run.app.which = installed("git", "cargo")
        await run.press("f4", "y")
        assert len(programs.runs) == 1 and programs.runs[0][0][:2] == ("cargo", "install")
        assert "ended with exit code 1" in run.line("composer-head")


async def test_the_help_page_names_the_new_commands() -> None:
    """f1 opens the help page, and its text names the honesty commands."""
    async with running("simple_turn") as run:
        await run.press("f1")
        page = run.app.screen
        assert isinstance(page, TextScreen)
        text = " ".join(page.text.split())
        for expected in (
            "/trust [worktree] [commit or branch]",
            "/trust-file <path>",
            "/honesty-review",
            "/honesty [mode]",
            "/git",
            "f4",
            "gitui by default",
            "CALU_GIT_TOOL",
        ):
            assert expected in text


# ------------------------------------------------------------------ /new and /fork (D208)


async def test_fork_asks_calu_serve_and_ends_the_client_to_switch() -> None:
    """With a scripted session and a stand-in for the database; nothing is started."""
    session = FakeSession()
    access = FakeAdmin(session, password="secret")
    async with running("simple_turn", session=session, admin=access) as run:
        await command(run, "/fork carry on")
        assert isinstance(run.app.screen, PasswordScreen)
        await run.press(*"secret", "enter")
        await run.pilot.pause()
        (wanted,) = access.requests
        assert (wanted.kind, wanted.prompt, wanted.label) == ("fork", "carry on", "calu attach")
        assert wanted.conversation_id == run.app.model.conversation_id
        assert wanted.directory == run.app.model.workspace
        assert run.app.switch_to == "started-1"


async def test_new_needs_no_conversation_and_says_why_nothing_started() -> None:
    """`/new` in a session without a conversation asks `calu serve`. The scripted request is
    refused: the client shows the reason and stays."""
    session = FakeSession()
    session.conversation_id = None
    access = FakeAdmin(session)
    access.fail = "no `calu serve` answered for ada on box"
    async with running("simple_turn", session=session, admin=access) as run:
        assert run.app.model.conversation_id is None
        await command(run, "/new")
        await run.pilot.pause()
        assert access.requests == [] and run.app.switch_to is None
        assert "no session started: no `calu serve` answered" in run.app.message


@pytest.mark.parametrize("line", ["/new", "/fork"])
async def test_a_new_session_asks_before_it_ends_a_running_turn(line: str) -> None:
    session = FakeSession()
    access = FakeAdmin(session)
    async with running("escalation", session=session, admin=access) as run:
        await command(run, line)
        assert isinstance(run.app.screen, ConfirmScreen)
        await run.press("enter")
        assert access.requests == [] and "no session started" in run.app.message
        await command(run, line)
        await run.press("y")
        await run.pilot.pause()
        assert len(access.requests) == 1 and run.app.switch_to == "started-1"


async def test_without_the_credential_fork_names_the_command_instead() -> None:
    session = FakeSession()
    async with running(
        "simple_turn", session=session, admin=FakeAdmin(session, credential=False)
    ) as run:
        await command(run, "/fork")
        await run.pilot.pause()
        assert "calu start --fork" in run.app.message and run.app.switch_to is None


# ------------------------------------------------------------------ calu_admin (D213)


async def test_with_the_sessions_database_known_a_typed_password_logs_in_there(tmp_path) -> None:
    """The access logs in as `calu_admin` with a typed password, and the session's database is used.

    Without a password the access asks for one (`PasswordNeeded`). A typed password makes a
    connection attempt to 127.0.0.1:1, which nothing answers. That failure is an `AdminFailed`
    and not a `PasswordNeeded`. The credential store here is empty; the access looks in it
    once, for a stored login of the same database without a password.
    """
    from calu.setup import USER_ROLE, user_login

    place = user_login(Target.parse("host=127.0.0.1 port=1 dbname=calu user=calu_owner"), "")
    assert place.conninfo["user"] == USER_ROLE
    access = StoreAdmin(CredentialStore(tmp_path / "none.json"), database=place)
    assert access.problem() is None and access.needs_password()
    with pytest.raises(PasswordNeeded, match="needs the calu user password"):
        await access.set_honesty_mode("track", None, None)
    # Nothing listens on that port: the failure is reported, not taken for a wrong password.
    with pytest.raises(AdminFailed) as failed:
        await access.set_honesty_mode("track", None, "typed")
    assert not isinstance(failed.value, PasswordNeeded)


# ------------------------------------------------------------------ /running and /switch (D214)


def running_row(
    session_id: str,
    directory: str,
    hostname: str | None = None,
    address: str = "127.0.0.1:7000",
    silent_for_s: float = 0.0,
) -> herd.SessionRow:
    """Build a row of a running session for the scripted database access.

    Args:
        session_id: The session's id.
        directory: Its project directory.
        hostname: Its host; None means this machine.
        address: Where it serves clients; "" for none.
        silent_for_s: Seconds since it last said it was running.

    Returns:
        The row.
    """
    import socket
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    return herd.SessionRow(
        id=session_id,
        hostname=socket.gethostname() if hostname is None else hostname,
        os_user="ada",
        directory=directory,
        state="idle",
        state_since=now,
        started_at=now,
        ended_at=None,
        conversation_id=None,
        open_escalations=0,
        address=address,
        silent_for_s=silent_for_s,
    )


async def test_switch_ends_the_client_for_the_one_session_the_id_names() -> None:
    """With a scripted session and a stand-in for the database; nothing is attached."""
    session = FakeSession()
    access = FakeAdmin(session)
    access.running = [running_row("aaaa1111", "/w/one"), running_row("bbbb2222", "/w/two")]
    async with running("simple_turn", session=session, admin=access) as run:
        await command(run, "/running")
        assert isinstance(run.app.screen, TextScreen)
        await run.press("escape")
        await command(run, "/switch zz")
        await run.pilot.pause()
        assert run.app.switch_to is None and "0 running sessions start with zz" in run.app.message
        await command(run, "/switch bbbb")
        await run.pilot.pause()
        assert run.app.switch_to == "bbbb2222"


def test_only_a_session_calu_attach_accepts_can_be_switched_to() -> None:
    from calu.tui.app import switch_refusal

    assert switch_refusal(running_row("a1", "/w"), "calu-7d41") == ""
    assert switch_refusal(running_row("a1", "/w"), "a1") == "it is the session this client shows"
    assert switch_refusal(running_row("a1", "/w", hostname="elsewhere"), None) == (
        "it runs on host elsewhere"
    )
    assert "silent for 60 min" in switch_refusal(running_row("a1", "/w", silent_for_s=3600), None)
    assert switch_refusal(running_row("a1", "/w", address=""), None) == "it serves no clients"


async def test_switch_refuses_what_calu_attach_would_not_attach_to_and_stays() -> None:
    """A session of another host, a stale one, one without address and this one are refused.

    With a scripted session and a stand-in for the database; nothing is attached.
    """
    session = FakeSession()
    access = FakeAdmin(session)
    access.running = [
        running_row("far1", "/w/one", hostname="elsewhere"),
        running_row("old1", "/w/two", silent_for_s=3600),
        running_row("mute1", "/w/three", address=""),
        running_row(str(session.calu_session_id), "/work/myproject"),
        running_row("ok01", "/w/four"),
        running_row("ok02", "/w/five"),
    ]
    async with running("simple_turn", session=session, admin=access) as run:
        await command(run, "/running")
        page = run.app.screen
        assert isinstance(page, TextScreen)
        lines = page.text.splitlines()
        marked = [line for line in lines if line.startswith("▸ ")]
        assert [line.split()[1] for line in marked] == ["ok01", "ok02"]
        assert any("far1" in line and "runs on host elsewhere" in line for line in lines)
        await run.press("escape")
        for wanted, reason in (
            ("far", "runs on host elsewhere"),
            ("old", "silent for 60 min"),
            ("mute", "serves no clients"),
            ("calu", "is the session this client shows"),
        ):
            await command(run, f"/switch {wanted}")
            await run.pilot.pause()
            assert run.app.is_running and run.app.switch_to is None
            assert reason in run.app.message, wanted
        await command(run, "/switch ok")
        await run.pilot.pause()
        assert run.app.switch_to is None and "2 running sessions start with ok" in run.app.message
        await command(run, "/switch ok01")
        await run.pilot.pause()
        assert run.app.switch_to == "ok01"


@pytest.mark.parametrize(
    ("line", "target"),
    [
        ("/switch ok01", "ok01"),
        ("/new", "started-1"),
        ("/fork", "started-1"),
        ("/rewind 2", "started-1"),
    ],
)
async def test_leaving_for_another_session_with_held_drafts_asks_first(
    line: str, target: str
) -> None:
    """After a no the client stays, keeps the drafts and has asked for no session.

    With a scripted session and a stand-in for the database; nothing is started.
    """
    session = FakeSession()
    access = FakeAdmin(session)
    access.running = [running_row("ok01", "/w/four")]
    async with running("simple_turn", session=session, admin=access) as run:
        run.app.run_command("hold", "do not lose me")
        await command(run, line)
        await run.pilot.pause()
        assert "1 held draft is not sent and will be lost" in run.line("composer-head")
        await run.press("n")
        assert run.app.switch_to is None and access.requests == []
        assert run.app.held == ["do not lose me"]
        await command(run, line)
        await run.pilot.pause()
        await run.press("y")
        await run.pilot.pause()
        assert run.app.switch_to == target


async def test_held_drafts_are_asked_about_after_the_question_about_a_running_turn() -> None:
    """Drafts are usually held while a turn runs, so `/new` then asks both questions in a row.

    With a scripted session and a stand-in for the database; nothing is started.
    """
    session = FakeSession()
    access = FakeAdmin(session)
    async with running("escalation", session=session, admin=access) as run:
        run.app.run_command("hold", "do not lose me")
        await command(run, "/new")
        assert isinstance(run.app.screen, ConfirmScreen)
        await run.press("y")
        await run.pilot.pause()
        assert not isinstance(run.app.screen, ConfirmScreen)
        assert "1 held draft is not sent and will be lost" in run.line("composer-head")
        assert access.requests == []
        await run.press("y")
        await run.pilot.pause()
        assert len(access.requests) == 1 and run.app.switch_to == "started-1"


async def test_a_session_request_carries_project_model_effort_and_the_user() -> None:
    """With a scripted session and a stand-in for the database; nothing is started."""
    session = FakeSession()
    access = FakeAdmin(session)
    async with running("simple_turn", session=session, admin=access) as run:
        await command(run, "/new")
        await run.pilot.pause()
        (wanted,) = access.requests
        assert (wanted.project, wanted.model, wanted.effort) == ("myproject", "opus", "high")
        from calu.tui.app import client_os_user

        assert wanted.os_user == client_os_user()


def test_a_client_working_for_another_user_names_that_user(monkeypatch) -> None:
    from calu.launch import RunAs
    from calu.tui import app

    monkeypatch.setattr(app.asuser, "active", lambda: RunAs(uid=1234, gid=1234, home="/h"))
    assert app.client_os_user() == "1234"
    monkeypatch.setattr(
        app.asuser, "active", lambda: RunAs(uid=1234, gid=1234, home="/h", user="ada")
    )
    assert app.client_os_user() == "ada"


def test_git_for_a_commit_runs_as_the_user_the_client_works_for(
    tmp_path: Path, monkeypatch
) -> None:
    from calu.tui import app

    seen: dict[str, Any] = {}

    def fake_run(argv: list[str], **kwargs: Any) -> Any:
        """Record the call and answer like git."""
        import subprocess

        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, "4f2a9c1 Rename the helper\n", "")

    monkeypatch.setattr(app.asuser, "child", lambda: {"user": 1234, "env": {"PATH": "/bin"}})
    monkeypatch.setattr(app.subprocess, "run", fake_run)
    assert describe_commit(str(tmp_path), "HEAD") == "HEAD = 4f2a9c1 Rename the helper"
    assert seen["user"] == 1234 and seen["env"] == {"PATH": "/bin"}


def test_a_login_held_in_memory_needs_no_typed_password(tmp_path) -> None:
    held = Target.parse("host=127.0.0.1 port=1 dbname=calu user=calu_owner password=pw")
    access = StoreAdmin(CredentialStore(tmp_path / "none.json"), database=held)
    assert access.problem() is None and not access.needs_password()


@pytest.mark.parametrize(
    ("wanted", "loss"),
    [
        ("enforce-commit", "no longer wait"),
        ("track", "may run and be committed again"),
        ("off", "no marks are recorded"),
    ],
)
async def test_every_weaker_mode_than_enforce_says_what_is_lost_and_is_stored_after_a_yes(
    wanted: str, loss: str
) -> None:
    async with running("simple_turn") as run:
        access = run.app.admin
        assert isinstance(access, FakeAdmin)
        await run.session.emit("honesty.update", {"mode": "enforce", "marks": []})
        await run.pilot.pause()
        await command(run, f"/honesty {wanted}")
        question = run.app.screen
        assert isinstance(question, ConfirmScreen)
        assert loss in question.consequences[0] and access.modes == []
        await run.press("y")
        await run.pilot.pause()
        assert access.modes == [(wanted, "myproject")]
        assert run.app.model.honesty_mode == wanted


async def test_a_stored_mode_the_session_does_not_take_names_the_conversations_own_one() -> None:
    session = FakeSession()
    access = FakeAdmin(session)
    access.other_database = True  # stored, and the session keeps its mode
    async with running("simple_turn", session=session, admin=access) as run:
        await run.session.emit("honesty.update", {"mode": "track", "marks": []})
        await run.pilot.pause()
        await command(run, "/honesty enforce")
        await run.pilot.pause(0.4)
        assert access.modes == [("enforce", "myproject")]
        assert "still reports track" in run.app.message
        assert "this conversation has a mode of its own" in run.app.message


# ------------------------------------------------------------------ a late list of checkers


@pytest.mark.parametrize("listed", [True, False])
async def test_a_list_that_arrives_under_the_open_editor_does_not_change_what_is_saved(
    listed: bool,
) -> None:
    """The text goes to the checker it was opened for, also when the new list lacks it."""
    checkers = [
        {"name": name, "version": 1, "instructions": f"Judge the {name}."}
        for name in ("first", "second", "third")
    ]
    answers = [checkers, checkers if listed else [checkers[0], checkers[2]]]
    release = anyio.Event()
    asked = 0

    async def load() -> tuple[list[dict[str, Any]], str]:
        """Answer the first request at once and each later one when the test says so."""
        nonlocal asked
        asked += 1
        if asked > 1:
            await release.wait()
        return [dict(checker) for checker in answers[min(asked, 2) - 1]], ""

    async with running("simple_turn") as run:
        access = FakeAdmin()
        screen = CheckersScreen(load, access, run.app.palette)
        run.app.push_screen(screen)
        await run.pilot.pause()
        await run.press("r", "down", "e")
        assert screen.editing and asked == 2
        release.set()
        await run.pilot.pause()
        assert [checker["name"] for checker in screen.checkers] == [
            checker["name"] for checker in answers[1]
        ]
        if listed:
            assert (screen.current or {})["name"] == "second"
        await run.press("ctrl+s")
        assert screen.message == "unchanged; nothing was stored"
        screen.query_one("#checkers-editor").load_text("New rules.")  # type: ignore[attr-defined]
        await run.press("ctrl+s")
        await run.pilot.pause()
        assert access.saved == [("second", "New rules.")]


async def test_a_click_selects_the_checker_on_that_line() -> None:
    async with running("simple_turn") as run:
        await command(run, "/checkers")
        screen = run.app.screen
        assert isinstance(screen, CheckersScreen)
        names = [checker["name"] for checker in screen.checkers]
        assert len(names) == 3
        for index in (2, 0, 1):
            # The first row of the list is its padding.
            await run.pilot.click("#checkers-list", offset=(4, index + 1))
            await run.pilot.pause()
            assert (screen.current or {})["name"] == names[index]
        await run.pilot.click("#checkers-list", offset=(4, 0))
        await run.pilot.pause()
        assert (screen.current or {})["name"] == names[1]


@pytest.mark.parametrize(
    ("command_line", "harness"),
    [("/new", "pydantic_ai"), ("/fork", None), ("/rewind 2", None)],
)
async def test_a_new_session_is_asked_for_on_the_harness_of_this_one(
    command_line: str, harness: str | None
) -> None:
    """The model's name belongs to the harness. A conversation keeps its own harness, so a
    fork and a rewind name none."""
    session = FakeSession()
    session.model = "fireworks:some-model"
    snapshot = session.snapshot
    session.snapshot = lambda: {**snapshot(), "harness": "pydantic_ai"}  # type: ignore[method-assign]
    access = FakeAdmin(session)
    async with running("simple_turn", session=session, admin=access) as run:
        await command(run, command_line)
        await run.pilot.pause()
        (wanted,) = access.requests
        assert (wanted.model, wanted.harness) == ("fireworks:some-model", harness)


def test_a_session_that_names_no_harness_is_not_taken_for_claude_code() -> None:
    model = SessionModel()
    raw = FakeSession().snapshot()
    model.load_snapshot(raw)
    assert model.harness is None
    model.load_snapshot({**raw, "harness": "antigravity"})
    assert model.harness == "antigravity"


def test_the_units_to_judge_again_are_read_and_counted() -> None:
    state = honesty_from({"recheck": ["a.py:f (uses b.py:g)"], "recheck_count": 30})
    assert (state.recheck, state.recheck_count) == (["a.py:f (uses b.py:g)"], 30)
    listed = honesty_from({"honesty": {"recheck": ["a.py:f", "a.py:h"]}})
    assert listed.recheck_count == 2
    odd = honesty_from({"recheck": "all", "recheck_count": True})
    assert (odd.recheck, odd.recheck_count) == ([], 0)
