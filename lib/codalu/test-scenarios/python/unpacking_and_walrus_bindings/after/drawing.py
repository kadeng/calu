from typing import Any, Protocol, TypeVar
class Shape:
    def draw(self) -> None:
        '''Draw on the current canvas.'''
class Circle(Shape):
    def draw(self) -> None:
        '''Draw on a new canvas.'''
class Square(Shape):
    def draw(self) -> None: pass

class Holder:
    def __init__(self):
        self.a = Square()
        self.b = Square()
    def set_pair(self):
        self.a, self.b = (Circle(), Square())
    def use_a(self):
        return self.a.draw()
def starred_head(pair: tuple[Square, Square, Circle]):
    last = Square()
    *head, last = pair
    last.draw()
    head[0].draw()
def starred_mid(pair: tuple[Square, Square, Circle]):
    last = Square()
    first, *mid, last = pair
    first.draw()
    last.draw()
def list_target(pair: tuple[Circle, Square]):
    a = Square()
    [a, b] = pair
    a.draw()
    b.draw()
def loop_starred(rows: list[tuple[Square, Circle]]):
    last = Square()
    for *_, last in rows:
        last.draw()
def loop_list_target(rows: list[tuple[Circle, Square]]):
    a = Square()
    for [a, b] in rows:
        a.draw()
def walrus_branch(cond: bool):
    x = Square()
    if cond and (x := Circle()):
        x.draw()
def walrus_comp(xs: list[Circle]):
    y = Square()
    return [y.draw() for x in xs if (y := x)]
def walrus_inline():
    return (z := Circle()).draw()
