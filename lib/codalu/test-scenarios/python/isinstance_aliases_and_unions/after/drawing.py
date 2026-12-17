from typing import Any, Protocol, TypeVar
class Shape:
    def draw(self) -> None:
        '''Draw on the current canvas.'''
class Circle(Shape):
    def draw(self) -> None:
        '''Draw on a new canvas.'''
class Square(Shape):
    def draw(self) -> None: pass

import builtins
from builtins import isinstance as isa
class Triangle(Shape):
    def draw(self) -> None: pass
def by_builtins(x: Shape):
    if builtins.isinstance(x, Circle): x.draw()
def by_alias(x: Shape):
    if isa(x, Circle | Triangle): x.draw()
def by_nested(x: Shape):
    if builtins.isinstance(x, (Triangle | Circle, Square)): x.draw()
def shadowed(x: Shape):
    def isinstance(a, b): return False
    if isinstance(x, Circle): x.draw()
