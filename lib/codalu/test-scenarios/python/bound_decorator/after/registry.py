class Incoming:
    def record(self, fn): return lambda: fn()
class Outgoing:
    def record(self, fn): return fn
