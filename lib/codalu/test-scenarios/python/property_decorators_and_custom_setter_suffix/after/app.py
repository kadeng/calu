import builtins
from builtins import property as prop
import functools as ft
from functools import cached_property as cp
from typing import Protocol
from base import BaseProp
from shapes import Circle

class HasItem(Protocol):
    @property
    def item(self) -> Circle: ...

class CachedDirect:
    @ft.cached_property
    def item(self) -> Circle: return Circle()

class CachedAlias:
    @cp
    def item(self) -> Circle: return Circle()

class AliasedProp:
    @prop
    def item(self) -> Circle: return Circle()

class BuiltinProp:
    @builtins.property
    def item(self) -> Circle: return Circle()

class FunctionalBox:
    def _get(self) -> Circle: return Circle()
    item = prop(_get)
    @item.setter
    def item(self, value: Circle): pass

class SubProp(BaseProp):
    @BaseProp.item.setter
    def item(self, value: int): pass

class Router:
    def setter(self, fn): return fn

router = Router()

class App:
    @router.setter
    def handle(self): return 1
    @router.setter
    def setter(self): return 2

def read_cached(a: CachedDirect, b: CachedAlias, c: AliasedProp, d: BuiltinProp):
    return a.item.draw(), b.item.draw(), c.item.draw(), d.item.draw()

def read_proto(h: HasItem):
    return h.item

def write_func(f: FunctionalBox):
    f.item = Circle()

def write_sub(s: SubProp):
    s.item = 2

def run_app(a: App):
    return a.handle(), a.setter()
