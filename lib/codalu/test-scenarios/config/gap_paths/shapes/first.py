from typing import Protocol


class Drawable(Protocol):
    def draw(self) -> None: ...


class Shape:
    def draw(self) -> None:
        pass
