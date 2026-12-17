class Circle:
    def draw(self): return 1
class Square:
    def draw(self): return 2
class Box:
    def __init__(self, item): self.item = item
DEFAULT_SHAPE = Square()
