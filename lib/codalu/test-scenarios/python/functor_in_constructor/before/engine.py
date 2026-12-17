from typing import Protocol
class Pred(Protocol):
    def __call__(self, x: int) -> bool: ...
class Filter:
    def __init__(self, keep: Pred): self.keep = keep
    def choose(self, rows: list[int]): return [x for x in rows if self.keep(x)]
