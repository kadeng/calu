from typing import Protocol

class Sender(Protocol):
    def send(self, *, msg: str) -> None: ...

class ConcreteSender:
    def send(self, msg: str) -> None: pass

class HasVal(Protocol):
    @property
    def val(self) -> int: ...
    @val.setter
    def val(self, v: int) -> None: ...

class BaseVal:
    @property
    def val(self) -> int: return 1

class ReverseVal(BaseVal):
    @BaseVal.val.setter
    def val(self, v: int) -> None: pass
    @property
    def val(self) -> int: return super().val

def run(s: Sender, h: HasVal) -> int:
    s.send(msg="hi")
    h.val = 5
    return h.val
