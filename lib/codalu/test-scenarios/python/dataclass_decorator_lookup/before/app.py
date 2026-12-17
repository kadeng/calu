import dataclasses
def dataclass(c): return c
@dataclass
class Local:
    def __post_init__(self): pass
@dataclasses.dataclass(init=ENABLED)
class Item:
    def __post_init__(self): pass
def local(): return Local()
def make(): return Item()
