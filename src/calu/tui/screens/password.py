"""Asks for the calu user password.

Asked before the client uses the user login at the database (`calu.tui.adminaccess`), for
example to save a checker's instructions, to set `honesty.mode`, to list or rename sessions, to
start a session, or to add, list or remove temporary rules. The typed password is
shown as dots, is passed to the caller once and is not kept by the screen.
"""

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Static

from calu.tui.screens.base import ClosesOnce
from calu.tui.theme import Palette
from calu.tui.widgets.chrome import KeyLine


class PasswordScreen(ClosesOnce[str | None], ModalScreen[str | None]):
    """A box with one hidden input; dismissed with the password, or None after Escape."""

    def __init__(self, purpose: str, palette: Palette, problem: str = "") -> None:
        """Create the question.

        Args:
            purpose: What the password is needed for, one sentence.
            palette: The colours of the texts.
            problem: What went wrong with an earlier answer ("wrong password"), or "".
        """
        super().__init__()
        self.purpose = purpose
        self.palette = palette
        self.problem = problem

    def compose(self) -> ComposeResult:
        """Build the box: the purpose, the input, the keys.

        Yields:
            One container with the title, the purpose, any problem with an earlier answer, the
            input and the keys.
        """
        palette = self.palette
        with Vertical(id="password-box"):
            yield Static(Text("calu user password", f"bold {palette.orange}"))
            yield Static(Text(self.purpose, palette.fg))
            if self.problem:
                yield Static(Text(self.problem, palette.red))
            yield Input(password=True, id="password-input")
            yield KeyLine(Text("enter confirms · esc cancels", palette.faint))

    def on_mount(self) -> None:
        """Put the cursor into the input."""
        self.query_one(Input).focus()

    def on_input_submitted(self, message: Input.Submitted) -> None:
        """Hand the password to the caller; an empty input counts as a cancel.

        Args:
            message: The submitted input.
        """
        message.stop()
        self.dismiss(message.value or None)

    def key_escape(self) -> None:
        """Close without a password."""
        self.dismiss(None)
