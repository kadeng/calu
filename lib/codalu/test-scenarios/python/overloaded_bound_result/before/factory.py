from typing import overload
class Fast:
    def run(self): return 1
class Safe:
    def run(self): return 0
@overload
def worker(kind: int) -> Fast: ...
@overload
def worker(kind: str) -> Safe: ...
def worker(kind): return Fast() if isinstance(kind, int) else Safe()
