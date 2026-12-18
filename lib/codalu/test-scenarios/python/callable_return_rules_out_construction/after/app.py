from collections.abc import Callable as Call
from typing import Any, Awaitable, Callable

from hooks import Hook


class Log:
    def __init__(self):
        """Start a log with one line."""
        self.lines = ["started"]


class Child(Log):
    pass


class Text(str):
    def __init__(self):
        """Start a text."""


class Meta(type):
    pass


class Odd(metaclass=Meta):
    def __init__(self):
        """Start an odd one."""


def run(
    done: Callable[[], None],
    flag: Callable[[], bool],
    maybe: Callable[..., str | None],
    aliased: Call[[], None],
    hook: Hook,
    make: Callable[[], Log],
    base: Callable[[], object],
    anything: Callable[[], Any],
    bare: Callable,
    later: Callable[[], Awaitable[None]],
    other,
):
    done()
    flag()
    maybe()
    aliased()
    hook()
    make()
    base()
    anything()
    bare()
    later()
    other()


def rebound(done: Callable[[], None]):
    done = Log
    done()
