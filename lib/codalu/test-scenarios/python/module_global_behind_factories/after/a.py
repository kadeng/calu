import torch.nn as nn


class Net(nn.Module):
    def forward(self, x):
        return x + 1


class Other:
    def __call__(self, x):
        return x


MODEL = Net()
OTHER = Other()
