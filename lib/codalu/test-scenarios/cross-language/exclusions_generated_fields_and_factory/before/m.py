from typing import Protocol, TypeVar
class Drawable(Protocol):
    def draw(self) -> None: ...
class Circle:
    def draw(self) -> None: pass
from dataclasses import dataclass as record, field
@record
class Base:
    unused: int = field(init=False)
    name: str
@record
class Frame(Base):
    item: Drawable = field(kw_only=True)
Frame('a', item=Circle())
