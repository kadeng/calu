class A:
    def show(self): pass
class B:
    def show(self): pass
def loop(pair: tuple[A, B]):
    for item in pair: item.show()
def comprehension(pair: tuple[A, B]): return [v.show() for v in pair]
def direct(pair: tuple[A, B]):
    first, last = pair
    first.show()
    last.show()
