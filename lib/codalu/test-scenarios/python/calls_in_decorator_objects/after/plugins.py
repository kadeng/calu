class Registry:
    def register(self, fn): return fn
def registry() -> Registry: return Registry() or Registry()
def other() -> Registry: return Registry()
