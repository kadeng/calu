import asyncio
from typing import Protocol

def _draw(self) -> None: return None

class NetProto(asyncio.Protocol):
    def data_received(self, data: bytes) -> None: pass

class AttrOnly(Protocol):
    flag: bool

class DrawAlias(Protocol):
    def draw(self) -> None: ...

class Canvas:
    flag: bool = True
    draw = _draw

class DynBase:
    def __getattr__(self, name: str): return lambda: None

class DynChild(DynBase):
    pass

class OptionalHooks(Protocol):
    def on_done(self) -> None: ...

# codalu: implements OptionalHooks
class HookImpl:
    pass

def use(d: DrawAlias, a: AttrOnly) -> None:
    d.draw()

def use_hooks(h: OptionalHooks) -> None:
    pass

def call_dyn(d: DynChild) -> None:
    d.draw()

use_hooks(HookImpl())
