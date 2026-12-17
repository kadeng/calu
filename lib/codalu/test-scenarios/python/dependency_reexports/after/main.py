from plugins import add
class Extension:
    def activate(self): return 1
def register(x: Extension): add(x)
