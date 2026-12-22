"""Papers on the desk."""


class Paper:
    """A sheet of paper."""

    def text(self) -> str:
        """Return the word "paper"."""
        return "paper"


class Receipt(Paper):
    """A receipt."""

    def pay(self) -> None:
        """Do nothing: a receipt is paid already."""


class Invoice:
    """An invoice."""

    def text(self) -> str:
        """Return the text of a receipt."""
        return "a receipt over 4 euros"

    def pay(self) -> None:
        """Do nothing yet."""
