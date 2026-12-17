from typing import Any, Protocol, TypeVar
class Shape:
    def draw(self) -> None:
        '''Draw on the current canvas.'''
class Circle(Shape):
    def draw(self) -> None:
        '''Draw on a new canvas.'''
class Square(Shape):
    def draw(self) -> None: pass

class Triangle(Shape):
    def draw(self) -> None: pass
class Box:
    item: Shape
def or_match(x: Shape):
    match x:
        case Circle() | Triangle():
            x.draw()
def nested_as_clean(b: Box):
    match b:
        case Box(item=Circle() as c):
            c.draw()
def nested_as_prior(b: Box):
    c = Square()
    match b:
        case Box(item=Circle() as c):
            c.draw()
