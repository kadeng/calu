"""What forms and letters are built on."""


class Base:
    """A form without content."""

    def title(self) -> str:
        """Return an empty title."""
        return ""


class LetterBase:
    """A letter without content."""

    def title(self) -> str:
        """Return the salutation of a letter."""
        return "Dear reader"
