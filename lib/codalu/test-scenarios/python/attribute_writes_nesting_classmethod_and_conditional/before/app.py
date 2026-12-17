class Circle:
    def draw(self): return 1
class Square:
    def draw(self): return 0
class Box:
    def __init__(self):
        self.x = Square()
        self.y = Square()
    def setup(self):
        def init():
            self.x = Circle()
        init()
    @classmethod
    def configure(cls):
        cls.x = Circle()
    def multiline(self):
        (
            self.
            y
        ) = Circle()
    def run_self(self):
        return self.x.draw(), self.y.draw()

def conditional_external(b: Box, cond: bool):
    if cond:
        b.x = Circle()
    return b.x.draw()
