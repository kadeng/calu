from native import Model as Train
def fit(): return Train()
def load(lib): return lib.Model.load()
def build(lib): return lib.Model()
def after(lib): return lib.Network()
def assign(lib): return lib.Model
def unrelated(lib): return lib.create()
