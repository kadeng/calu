"""Texts, cut and quoted."""


def shorten(text: str, width: int) -> str:
    """Cut a text to a width; a cut text ends in "..."."""

    def fits() -> bool:
        """Say whether the text is short enough."""
        return len(text) <= width

    return text if fits() else text[: width - 3] + "..."


def quote(text: str) -> str:
    """Put a text in single quotes."""
    return f"'{text}'"
