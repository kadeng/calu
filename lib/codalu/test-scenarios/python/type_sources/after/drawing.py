from typing import Any, Protocol, TypeVar
class Shape:
    def draw(self) -> None:
        '''Draw on the current canvas.'''
class Circle(Shape):
    def draw(self) -> None:
        '''Draw on a new canvas.'''
class Square(Shape):
    def draw(self) -> None: pass

from typing import Union, Optional
class Scene:
    def __init__(self, current: Circle): self.current=current
    @property
    def selected(self) -> Circle: return self.current
    def active(self) -> Circle: return self.selected
class Gallery:
    scene: Scene
    def run(self): self.scene.active().draw()
def build(seed: str) -> Scene: return Scene(Circle())
async def load() -> Circle: return Circle()
async def loaded(): (await load()).draw()
def prop(x:Scene): x.selected.draw()
def field(x:Scene): x.current.draw()
def chain(seed:str): build(seed.strip()).active().draw()
def unpack(pair:tuple[Square,Circle]):
    first,second=pair
    first.draw()
    second.draw()
def elements(items:list[Circle]):
    for item in items: item.draw()
    items[0].draw()
def mapping(items:dict[str, Circle]):
    items["active"].draw()
    for value in items.values(): value.draw()
def nested(items:list[tuple[Circle,Square]]):
    for a,b in items:
        a.draw()
        b.draw()
def local():
    x=Circle()
    y=x
    y.draw()
def optional(x:Optional[Circle]): x.draw()
def union(x:Union[Circle,Square]): x.draw()
def reassigned(x:Square,cond:bool):
    if cond: x=Circle()
    x.draw()
def partial(x:Square,cond:bool):
    if cond: x=untyped()
    x.draw()
