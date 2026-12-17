from engine import accept
class Positive:
    def __call__(self, n: int) -> bool: return n >= 0
def keep(n: int): return accept(Positive(), n)
