import torch.nn as nn
class Classifier(nn.Module):
    def forward(self, x): return x
def predict(batch):
    model = Classifier()
    return model(batch)
def evaluate(model: nn.Module, batch): return model(batch)
