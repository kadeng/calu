import sys


class Shape:
    def __init__(self):
        """Start a shape."""


if sys.platform == "win32":

    class Base:
        pass

else:

    class Base(Shape):
        pass


class Chosen(Base):
    def __init__(self):
        """Start a chosen thing."""


class Made:
    def __new__(cls) -> Shape:
        """Return a shape in place of a made thing."""
        return Shape()

    def __init__(self):
        """Start a made thing."""


def make(cls):
    """Return a shape."""
    return Shape()


class Assigned:
    __new__ = make

    def __init__(self):
        """Start an assigned thing."""


class Late(TimeoutError):
    def __init__(self):
        """Start a late error."""
