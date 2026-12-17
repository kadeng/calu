from engine import Filter
class Even:
    def __call__(self, x: int) -> bool: return x % 2 == 0
def report(rows: list[int]): return Filter(Even()).choose(rows)
