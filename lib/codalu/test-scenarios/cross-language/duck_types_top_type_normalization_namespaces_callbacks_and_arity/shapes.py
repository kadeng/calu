from typing import Protocol
class TwoArgProtocol(Protocol):
    def draw(self, x: int, y: int) -> None: ...
class ZeroArg:
    def draw(self) -> None: pass
class TwoArg:
    def draw(self, x: int, y: int) -> None: pass
class AttrHolder:
    mode: str
    alias_fn = lambda self: None
def free_only_func(): pass
