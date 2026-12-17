class Cached:
    def __init__(self, fn): self.fn = fn
    def __call__(self, *a): return self.fn(*a)
class Meta(type):
    def __call__(cls, *a): return super().__call__(*a)
class Console:
    def __call__(self, msg: str) -> None: return None
console = Console()
