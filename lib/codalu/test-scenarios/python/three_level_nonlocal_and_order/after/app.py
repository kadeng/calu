from shapes import Circle, Square
def outer_late():
    def mid():
        def inner():
            nonlocal x
            x = Circle()
        inner()
    x = Square()
    mid()
    return x.draw()
def outer_passthrough():
    def mid():
        nonlocal x
        def inner():
            nonlocal x
            x = Circle()
        inner()
    x = Square()
    mid()
    return x.draw()
def outer_walrus(items: list[Circle]):
    def mid():
        def inner():
            nonlocal x
            return [x for item in items if (x := item)]
        inner()
    x = Square()
    mid()
    return x.draw()
