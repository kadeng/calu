"""Helpers of the shop."""

LIMIT = 40


def shorten(text: str, width: int) -> str:
    """Cut a text to a width; a cut text ends in "..."."""

    def fits() -> bool:
        """Say whether the text is short enough."""
        return len(text) <= width

    return text if fits() else text[: width - 3] + "..."


def quote(text: str) -> str:
    """Put a text in double quotes."""
    return f'"{text}"'


def label(name: str) -> str:
    """Return a name for a label, cut to 40 characters."""
    return shorten(name, LIMIT)
