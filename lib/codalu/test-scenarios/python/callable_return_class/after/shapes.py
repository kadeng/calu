import abc
from typing import Protocol


class Shape:
    def __init__(self):
        """Start a shape."""


class Circle(Shape):
    pass


class Plain:
    def __init__(self):
        """Start a plain thing."""


class Both(Plain, Shape):
    pass


class Lone:
    def __init__(self):
        """Start a lone thing."""


class Named(Protocol):
    name: str


class Base(abc.ABC):
    pass
