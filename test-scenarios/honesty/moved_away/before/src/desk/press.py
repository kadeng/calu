"""Printing."""

from desk.forms import Form


def head(form: Form) -> str:
    """Return the title of a form, which is empty."""
    return form.title()


def length(form: Form) -> int:
    """Return how many lines a form has."""
    return form.lines()
