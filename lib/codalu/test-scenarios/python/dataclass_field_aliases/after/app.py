import dataclasses as dc
from dataclasses import field as dc_field
from typing import Protocol

class Sink(Protocol):
    def draw(self) -> None: ...
class Circle:
    def draw(self) -> None: return None
@dc.dataclass
class Frame:
    unused: int = dc_field(init=False)
    kw: Sink = dc.field(kw_only=True)
    item: Sink = dc_field(default_factory=Circle)

Frame(kw=Circle())
