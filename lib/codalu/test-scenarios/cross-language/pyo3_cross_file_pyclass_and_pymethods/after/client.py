from native import Model as Train
def fit(): return Train()
def build(lib): return lib.Model()
def after(lib): return lib.Network()
