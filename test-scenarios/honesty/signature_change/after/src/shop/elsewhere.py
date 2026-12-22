"""Code that calls `line` on objects of unknown classes."""


def printed(things) -> str:
    """Return the lines of some things, joined by commas."""
    return ", ".join(thing.line() for thing in things)


def longest(things) -> int:
    """Return the length of the longest line."""
    return max(len(thing.line()) for thing in things)
