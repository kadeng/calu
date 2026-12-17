from typing import Protocol
from copy import copy

class Sink(Protocol):
    def send(self, value:int) -> int: ...

class Base:
    def send(self, value:int) -> int: return value

class Local(Base):
    def send(self, value:int) -> int: return super().send(value)

class Other:
    def send(self, value:int) -> int: return value + 1

class Relay:
    def __init__(self, target:Local): self.target=target
    def __enter__(self) -> 'Relay': return self
    def __exit__(self, *exc): pass
    def __call__(self, n:int): return self.target.send(n)

def run_base(s:Base):
    return s.send(1)

def run_role(s:Sink):
    return s.send(2)

def untyped(s):
    return s.send(3)

def issue():
    value=Local()
    with Relay(value) as sender:
        sender(10)
    run_role(value)
    run_base(value)
    untyped(Other())
    copy(value).send(5)
    values:list[Local] = [value]
    for item in iter(values):
        item.send(6)
    return sum(map(lambda n: value.send(n), [7,8]))
