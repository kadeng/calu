from ops import Cached, Meta, console
@Cached
def compute(x: int) -> int: return x + 1
class Widget(metaclass=Meta):
    pass
def main() -> int:
    console("hi")
    w = Widget()
    return compute(5)
