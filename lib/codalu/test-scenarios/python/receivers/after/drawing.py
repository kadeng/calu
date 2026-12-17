from typing import Any, Protocol, TypeVar
class Shape:
    def draw(self) -> None:
        '''Draw on the current canvas.'''
class Circle(Shape):
    def draw(self) -> None:
        '''Draw on a new canvas.'''
class Square(Shape):
    def draw(self) -> None: pass

class Child(Circle): pass
class Alien: pass
class Proxy:
    def __getattr__(self, name): return lambda: None
def inherited(x:Child): x.draw()
def exact(x:Circle): x.draw()
def abstract(x:Shape): x.draw()
def disjoint(x:Square|None): x.draw()
def missing(x:Alien): x.draw()
def dynamic(x:Proxy): x.draw()
def unknown(x:Any): x.draw()
def mixed(x:Any|Shape): x.draw()
def strongest(x:Any|Circle|Shape): x.draw()
def guarded(x:Shape):
    if isinstance(x,Circle): x.draw()
def matched(x:Shape):
    match x:
        case Circle(): x.draw()
def dead():
    if False: Circle().draw()
