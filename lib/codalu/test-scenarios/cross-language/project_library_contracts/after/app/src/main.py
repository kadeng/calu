from torch.nn import Module
from contextlib import closing as managed
from copy import copy as clone
class Model(Module):
    def forward(self, x): return x + 1
    def close(self): pass
def predict(m: Model, x):
    other = clone(m)
    with managed(other):
        return other(x)
