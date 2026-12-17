class A:
    def show(self): return 1
class B:
    def show(self): return 1
def loop(pair: tuple[A, B]):
    for item in pair: item.show()
def comprehension(pair: tuple[A, B]): return [v.show() for v in pair]
def direct(pair: tuple[A, B]):
    first, last = pair
    first.show()
    last.show()
