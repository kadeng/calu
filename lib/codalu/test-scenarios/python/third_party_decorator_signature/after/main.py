from tracing import traced
class Live:
    def write(self): return 2
class DryRun:
    def write(self): pass
@traced
def preview() -> DryRun: return DryRun()
def run(): preview().write()
