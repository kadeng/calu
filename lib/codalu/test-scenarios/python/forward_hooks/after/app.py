from torch.nn import Module
class Model(Module):
    def forward(self, x): return x
def log_output(module, args, output): return output + 1
def install(net: Model): return net.register_forward_hook(log_output)
def remove(handle): handle.remove()
def evaluate(net: Model, x): return net(x)
def direct(net: Model, x): return net.forward(x)
