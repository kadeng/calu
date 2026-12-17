from typing import Any, Protocol, TypeVar
class Shape:
    def draw(self) -> None:
        '''Draw on the current canvas.'''
class Circle(Shape):
    def draw(self) -> None:
        '''Draw a circle.'''
class Square(Shape):
    def draw(self) -> None: pass

class Drawable(Protocol):
    def draw(self) -> None:
        '''Draw without opening another canvas.'''
class Colored(Drawable, Protocol):
    def color(self) -> str: ...
class Child(Circle):
    def draw(self): pass
def consume(item:Drawable): item.draw()
def relay(item:Colored): consume(item)
def bind(item:Circle): relay(item)
def uncertain(item:Any): relay(item)
