from compat.json import loads
from compat.string import digits


def read(text):
    """Return the settings that a JSON text holds."""
    return loads(text)


def is_number(text):
    """Return whether the text has decimal digits only."""
    return all(letter in digits for letter in text)


def idle():
    """Return nothing."""
    return None
