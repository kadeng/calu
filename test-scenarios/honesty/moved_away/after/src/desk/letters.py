"""Letters."""

from desk.bases import LetterBase as Base


class Form(Base):
    """A form to fill in."""

    def lines(self) -> int:
        """Return how many lines the form has."""
        return 12
