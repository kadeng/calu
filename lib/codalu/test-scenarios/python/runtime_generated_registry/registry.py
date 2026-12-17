from dataclasses import dataclass as record
@record(frozen=True)
class Item:
    index: int
    def __post_init__(self): assert self.index >= 0
class Child(Item): pass
@record(frozen=True)
class Manual(Item):
    def __init__(self): pass
def first(): return 1
def second(): return 2
choices = {"one": first, "two": second}
def make(key): return Child(choices[key]())
def skip(): return Manual()
