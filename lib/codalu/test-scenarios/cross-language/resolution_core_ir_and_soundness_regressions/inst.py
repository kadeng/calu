class Foo:
    def __init__(self): pass
xs = [Foo()]
def bad_call(): return xs[0]()
