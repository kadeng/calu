from torch.nn import Module
class Net(Module):
    def forward(self, x): return x + 1
class Other(Module):
    def forward(self, x): return x + 2
class Pipeline:
    def __init__(self, model: Net):
        self.model = model
    def predict(self, batch):
        return self.model(batch)
def compare(other: Other, batch):
    return other(batch)
