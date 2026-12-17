from plugins import add
class Extension:
    def activate(self): return 0
def register(x: Extension): add(x)
