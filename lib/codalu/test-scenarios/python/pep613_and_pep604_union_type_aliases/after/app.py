from typing import TypeAlias as TA

class Op:
    def __call__(self, x: int) -> int: return x * 2
class Other:
    def __call__(self, x: int) -> int: return x + 1

Handler1: TA = Op | Other
Handler2 = Op | None

def use1(h: Handler1): return h(1)
def use2(h: Handler2): return h(1)
