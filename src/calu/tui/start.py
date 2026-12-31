"""Starting the full-screen client: whether it can run here, and running it.

This module imports nothing from Textual at import time, so `calu.cli` can import it in an
installation whose Textual is missing or of another version and ask `available()`.
"""

import importlib.metadata
import importlib.util
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from calu.db.target import Target

if TYPE_CHECKING:
    from calu.protocol.client import RelayTarget
    from calu.tui.app import Carry, TuiOptions

NOT_INSTALLED = (
    "the full-screen client's package textual is missing (install calu again: "
    "uv tool install --reinstall calu); using the line client"
)
"""What `calu attach` says on stderr when Textual is missing."""


@dataclass
class TuiExit:
    """What the full-screen client knew when it ended, for the lines printed after it.

    The client draws on the terminal's alternate screen, so nothing of it stays visible;
    `calu attach` prints these facts instead.
    """

    code: int
    """0 after the user detached or switched to another session; 1 if the connection ended for
    good, closed by the session or lost (`lost`)."""
    state: str
    """The last known state of the session."""
    conversation_id: str | None
    open_decisions: int
    """How many steps or questions waited for a decision."""
    message: str = ""
    """Why the connection ended for good, if it did: the session's reason, or the last
    connection error when it broke (`lost`)."""
    switch_to: str | None = None
    """The id of the session the caller attaches to next: one the user started or chose in the
    client (`/new`, `/fork`, `/rewind`, `/switch`), or the new row of the attached session after
    it was stopped and started again. None: no session follows."""
    lost: bool = False
    """True if the connection broke and could not be opened again: the session may still
    run."""
    closed_by: str = "the session"
    """Who closed the connection, when `message` is set and `lost` is not: the session, or
    the relay of a `calu serve` (`calu.attach.closer`)."""
    carry: Carry | None = None
    """What the user had written, for the client that attaches to `switch_to` next."""
    calu_session_id: str | None = None
    """The id of the session's row as the session last reported it: another one than at the
    attach if the session was stopped and started again meanwhile. None if the session never
    reported one."""


SUPPORTED = ((8, 2), (9, 0))
"""The Textual versions the client is written for: from the first, below the second (the
range of `textual` in `pyproject.toml`)."""


def problem() -> str | None:
    """Say why the full-screen client cannot run in this installation.

    Returns:
        None if a supported Textual is installed; `NOT_INSTALLED` without Textual; a line
        that names the installed and the supported versions for a Textual outside
        `SUPPORTED` (one installed beside calu, not as calu's dependency).
    """
    if importlib.util.find_spec("textual") is None:
        return NOT_INSTALLED
    try:
        found = importlib.metadata.version("textual")
    except importlib.metadata.PackageNotFoundError:
        return NOT_INSTALLED
    numbers: list[int] = []
    for part in found.split(".")[:2]:
        digits = "".join(char for char in part if char.isdigit())
        numbers.append(int(digits) if digits else 0)
    low, high = SUPPORTED
    if not low <= tuple(numbers) < high:
        return (
            f"the full-screen client needs textual >= {low[0]}.{low[1]} and < {high[0]} "
            f"(found {found}; install calu again: uv tool install --reinstall calu); "
            "using the line client"
        )
    return None


def available() -> bool:
    """Tell whether the full-screen client can run in this installation.

    Returns:
        True if a supported Textual is installed.
    """
    return problem() is None


def wants_full_screen(plain: bool) -> bool:
    """Decide which client `calu attach` starts.

    The line client is used in each of these cases, checked in this order:

    - `--plain` was given.
    - Standard input or output is not a terminal. Pipes and scripts therefore see the line
      client unchanged.
    - `TERM=dumb` or `CALU_ATTACH=plain` is set in the environment.
    - Textual is not installed or is a version the client is not written for. One line on
      stderr says so.

    Args:
        plain: Whether `--plain` was given.

    Returns:
        True for the full-screen client.
    """
    if plain or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    if os.environ.get("TERM") == "dumb" or os.environ.get("CALU_ATTACH") == "plain":
        return False
    missing = problem()
    if missing is not None:
        print(missing, file=sys.stderr)
        return False
    return True


def exit_lines(ended: TuiExit, again: str = "calu attach") -> list[str]:
    """Say what the terminal should show after the full-screen client has gone.

    Args:
        ended: What the client knew when it ended.
        again: The command that attaches to this session again, e.g. `CALU_TOKEN=<the same
            token> calu attach ws://127.0.0.1:8765` for a client that was given an address.

    Returns:
        The lines say why the connection ended (if the session closed it or it broke), which
        session and state there are, how many decisions wait, and how to attach again. After
        the relay refused the server token, the attach line asks for a new token, and a line
        before it says where to mint one.
    """
    from calu.attach import closer
    from calu.protocol.messages import CLOSE_SERVER_TOKEN_REVOKED

    lines = []
    if ended.closed_by == closer(CLOSE_SERVER_TOKEN_REVOKED):
        # The relay refuses that server token for good (revoked, or its server ended).
        again = again.replace("<the same token>", "<a new token>")
    if ended.lost:
        lines.append(f"the connection to the session was lost: {ended.message}")
        lines.append("the session may still run; its state below is the last one this client saw")
    elif ended.message:
        lines.append(f"{ended.closed_by} closed the connection: {ended.message}")
    else:
        lines.append("detached; the session keeps running")
    session = ended.conversation_id or "no Claude session yet"
    lines.append(f"session {session}: {ended.state}")
    if ended.open_decisions:
        count = ended.open_decisions
        what = "1 step waits" if count == 1 else f"{count} steps wait"
        lines.append(f"{what} for a decision")
    if ended.closed_by == closer(CLOSE_SERVER_TOKEN_REVOKED):
        lines.append(
            "that server token is refused from now on: `calu token mint --server` on the "
            "server's machine prints a new one"
        )
    lines.append(f"attach again with: {again}   (the line client: add --plain)")
    return lines


def options_from(config: Path, history: Path, environ: Mapping[str, str]) -> TuiOptions:
    """Build the client's options from the settings file and the environment.

    Args:
        config: The settings file (`tui.toml`); it does not have to exist.
        history: The file the sent texts are kept in.
        environ: The environment; `CALU_TUI_THEME` overrides the theme of the file.

    Returns:
        The options hold the theme, bell, toasts, thinking, panel width, git tool and keys from
        the file. A panel width outside `PANEL_WIDTHS` is moved to the nearer limit silently:
        no problem is reported for it.
        Its problems are kept for the client to show. Both paths are included as well, so that
        the client stores later choices and the sent texts.
    """
    from calu.tui import settings
    from calu.tui.app import TuiOptions
    from calu.tui.theme import DARK

    stored = settings.load(config)
    return TuiOptions(
        show_thinking=stored.thinking,
        theme=environ.get("CALU_TUI_THEME") or stored.theme or DARK,
        bell=stored.bell,
        toasts=stored.toasts,
        panel_width=stored.panel_width,
        git_tool=stored.git_tool,
        keys=stored.keys,
        settings_path=config,
        history_path=history,
        problems=stored.problems,
    )


def run_tui(
    address: str,
    token: str,
    after_seq: int = 0,
    show_thinking: bool = True,
    database: Target | None = None,
    admin_problem: str | None = None,
    relay: RelayTarget | None = None,
    gone: Callable[[], bool] | None = None,
    carry: Carry | None = None,
) -> TuiExit:
    """Run the full-screen client until the user detaches or switches, or the connection ends.

    A switch to another session ends the client too: `TuiExit.switch_to` then names the session,
    and the caller attaches to it.

    The connection ends for good when the session or the relay closes it, or when it breaks
    and cannot be opened again; `TuiExit.lost` tells the two apart.

    Blocks, and takes over the terminal while it runs. The session keeps running when the
    client ends. The settings come from `tui.toml` (`calu.tui.settings`); the environment
    variable `CALU_TUI_THEME` overrides the theme, and `NO_COLOR` draws without colours.

    Args:
        address: The address `calu run` printed (`ws://host:port` or `unix:<path>`).
        token: The client token.
        after_seq: The first subscription continues after this sequence number.
        show_thinking: False starts with thinking collapsed; True leaves it to the setting
            `thinking` of `tui.toml`.
        database: The login of `calu_admin` at the session's database, without a password
            (`calu.setup.user_login`): settings are then changed there with the calu user
            password the user types. None uses this machine's `user` login.
        admin_problem: Why nothing can be changed from this client, when there is no
            `database` and this machine's `user` login is not the session's (D228);
            None otherwise.
        relay: The `calu serve` relay the address goes through (D242): `/running`,
            `/switch`, `/new`, `/fork` and `/rewind` then ask the relay instead of the
            database. None for a session's own address.
        gone: Tells whether the session's process is known to be gone; the client then ends
            at once when its connection breaks (`calu.tui.connection.Link`). None tries
            again for `calu.attach.REDIAL_FOR_S` seconds.
        carry: What the client before this one was left with (`TuiExit.carry`).

    Returns:
        What the client knew when it ended.

    Raises:
        OSError: If the address cannot be reached.
        calu.protocol.client.RequestFailed: If the session refuses the token.
    """
    from calu.tui import settings
    from calu.tui.app import CaluApp
    from calu.tui.connection import protocol_connector

    options = options_from(settings.config_path(), settings.history_path(), os.environ)
    options.after_seq = after_seq
    options.show_thinking = options.show_thinking and show_thinking
    options.read_name = True
    options.gone = gone
    options.carry = carry or options.carry
    from calu.tui.adminaccess import AdminAccess, RelayAdmin, StoreAdmin

    admin: AdminAccess = StoreAdmin(database=database, unavailable=admin_problem)
    if relay is not None:
        admin = RelayAdmin(relay, admin_problem or "")
    app = CaluApp(protocol_connector(address, token), options, admin=admin)
    app.run()
    if app.link.error is not None:
        raise app.link.error
    model = app.model
    return TuiExit(
        code=1 if app.link.closed_reason else 0,
        state=model.state,
        conversation_id=model.conversation_id,
        open_decisions=len(model.decisions),
        message=app.link.closed_reason,
        switch_to=app.switch_to,
        carry=app.carry,
        lost=app.link.lost,
        closed_by=app.link.closed_by,
        calu_session_id=model.calu_session_id,
    )
