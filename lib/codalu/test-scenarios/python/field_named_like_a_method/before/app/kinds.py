"""Types that the fields of `places` have, some of them under another name."""

from collections.abc import Callable
from typing import Protocol, TypeAlias

import vendored

Number: TypeAlias = int
Count = int
Handler = Callable[[], str]
Later = Handler


class Speaks(Protocol):
    """Anything that can be called for a text, a function included."""

    def __call__(self) -> str: ...


class Foreign(vendored.Thing):
    """A class whose base isn't known."""
