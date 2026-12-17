from collections import defaultdict
from dataclasses import dataclass, field
from functools import partial
from types_mod import ChangeQueue, StrQueue, MailerList

class Point:
    def __init__(self, x=0): pass
    @staticmethod
    def helper(): return 1

class Factory:
    def __init__(self, cls: type[Point]):
        self.cls: type[Point] = cls
    def make(self):
        return self.cls(1)

@dataclass
class Box:
    item: Point = field(default_factory=Point)

def higher_order(rows):
    a = list(map(Point, rows))
    b = partial(Point, 5)
    c = defaultdict(Point)
    d = Point.helper()
    return a, b, c, d

def optional_fallback(flag: bool):
    cls = None
    if flag:
        from types_mod import ChangeQueue as cls
    return cls()

def use_aliases(xs: MailerList):
    q = StrQueue(1)
    q.push("a")
    return xs[0].send()
