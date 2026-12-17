from typing import Protocol
class Drawable(Protocol):
    def draw(self, canvas: list[str]) -> None:
        '''Append one label without replacing previous entries.'''
        ...
# codalu: implements Drawable
class Shape:
    '''Shapes have a label.'''
    def draw(self, canvas: list[str]) -> None: canvas.append("shape")
class Circle(Shape):
    def draw(self, canvas: list[str], extra: int) -> None: canvas.append("circle")
class Square(Shape):
    def draw(self, canvas: list[str]) -> None: canvas.append("square")
def render(item: Drawable, canvas: list[str]) -> None:
    item.draw(canvas)
