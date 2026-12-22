"""Sheets and pages."""


class Sheet:
    """A sheet of paper."""

    def render(self) -> str:
        """Return the sheet as text."""
        return "sheet"


class Card:
    """A piece of cardboard."""

    def render(self) -> str:
        """Return the card as text."""
        return "card"


class Page(Card):
    """A sheet with a number."""

    number: int = 0
