"""What all screens of the client share: a screen closes once."""

from textual.await_complete import AwaitComplete
from textual.screen import Screen


class ClosesOnce[ResultT](Screen[ResultT]):
    """A screen for which a second `dismiss` does nothing; every screen here is one.

    Two keys that arrive in one burst (a paste, a slow SSH connection) are both delivered to
    the screen that was shown when they came. The first one closes it. Textual's `dismiss`
    would then, for the second one, close the screen below, or end the client if there is none.
    """

    def dismiss(self, result: ResultT | None = None) -> AwaitComplete:
        """Close the screen with a result, unless it is closed already or covered by another.

        Args:
            result: What the caller of `push_screen` gets.

        Returns:
            Something to await until the screen is gone.
        """
        return super().dismiss(result) if self.is_active else AwaitComplete()
