from typing import Protocol, TypeVar
class Drawable(Protocol):
    def draw(self) -> None: ...
class Circle:
    def draw(self) -> None: pass
from dataclasses import dataclass
@dataclass
class Frame:
    item: Drawable
def show(d: Drawable): d.draw()
def render(f: Frame): f.item.draw()
def main(): render(Frame(Circle()))
show(Circle())
