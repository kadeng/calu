from torch.nn import Module as Layer
class Scale(Layer):
    def forward(self, x): return x * 2
def batch(layer: Scale, xs): return [layer(x) for x in xs]
