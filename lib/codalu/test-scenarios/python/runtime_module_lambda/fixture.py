def one():
    return 1


def two():
    return 2


first = lambda: one()
nested = lambda: (lambda: two())()


def use():
    first()
    return nested()
