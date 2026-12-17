class Sink:
    def emit(self, event): pass
class Audit(Sink):
    def emit(self, event): print(event)
class Counter(Sink):
    def emit(self, event): self.total += 1
