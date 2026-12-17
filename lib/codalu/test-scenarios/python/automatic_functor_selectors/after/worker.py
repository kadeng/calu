from collections.abc import Callable
class Format:
    def __call__(self, value: int) -> str: return hex(value)
def apply(fn: Callable[[int], str], value: int): return fn(value)
