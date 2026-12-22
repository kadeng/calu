"""Sheets and pages."""


class Sheet:
    """A sheet of paper."""

    def render(self) -> str:
        """Return the sheet as text."""
        return "sheet"


class Page(Sheet):
    """A sheet with a number."""

    number: int = 0
