import torch.nn as nn
class Classifier(nn.Module):
    def forward(self, x): return x + 1
def predict(batch):
    model = Classifier()
    return model(batch)
def evaluate(model: nn.Module, batch): return model(batch)
