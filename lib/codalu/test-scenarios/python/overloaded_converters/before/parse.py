from typing import overload
@overload
def parse(value: int) -> int: ...
@overload
def parse(value: str, base: int = 10) -> int: ...
def parse(value, base=10):
    return value if isinstance(value, int) else int(value, base)
