from compat import cached_property, cast
import shapes
from shapes import Circle, Square, Box
import api

def match_or_soundness(b: Box):
    match b:
        case Box(item=(Circle() | shapes.DEFAULT_SHAPE) as c):
            c.draw()

def pytest_mocker(mocker):
    mocker.patch.object(Circle, "draw")

def cross_file_cast(x):
    cast(Circle, x).draw()
    cast(val=x, typ=Circle).draw()

def late_typing_cast(x):
    y = t.cast(Circle, x)
    return y.draw()

def empty_star_and_walrus():
    first, *mid, last = (Square(), Circle())
    z = Square()
    (z := Circle()).draw()
    return first, mid, last, z

class Base:
    @property
    def item(self) -> Circle: return Circle()

class MidBase(Base):
    pass

class Child(MidBase):
    @MidBase.item.setter
    def item(self, v: Circle) -> None: pass

    @cached_property
    def cached(self) -> Circle: return Circle()

    @api.handler.setter
    def not_a_setter(self) -> None: pass

    def set_val(self: "Child"):
        self.val = Circle()

    @classmethod
    def configure(cls: type["Child"]):
        cls.shared = Circle()

def use_child(c: Child):
    c.cached.draw()
    c.val.draw()
    c.shared.draw()

import typing as t
