from typing import Protocol
class Named(Protocol):
    label: str
class Item:
    @property
    def label(self) -> str: return 'a'
class Dup:
    def go(self): pass
def use(x: Named): return x.label
def send(): return use(Item())
