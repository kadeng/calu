from collections.abc import Callable

from shapes import Shape

Maker = Callable[[], Shape]
