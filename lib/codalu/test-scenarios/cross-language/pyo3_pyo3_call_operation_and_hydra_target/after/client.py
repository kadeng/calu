from native import Scorer as S
def make(): return S()
def direct(lib): return lib.Scorer()
def explicit(obj): return obj.__call__("x")
def renamed(lib): return lib.Ranker()
def unrelated(fn): return fn("x")
