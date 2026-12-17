from functools import cache
class Live:
    def send(self): return 2
class Preview:
    def send(self): return 0
def inject(fn): return lambda: Live()
@cache
@inject
def from_settings() -> Preview: return Preview()
@cache
def local() -> Preview: return Preview()
