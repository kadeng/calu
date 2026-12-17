class Pair:
    def __init__(self, a, b=0): pass
class Special(metaclass=Factory):
    def __init__(self, a, b=0): pass
def invoke(make, args, cls: type[Pair]):
    make()
    make(1)
    make(1, b=2)
    make(*args)
    cls()
    Alias = Pair
    Alias()
