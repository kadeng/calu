from compat.json import loads


def raw(text):
    """Return the text as it is."""
    return loads(text)
