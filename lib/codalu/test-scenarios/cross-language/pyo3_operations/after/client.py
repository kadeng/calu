def examine(model):
    a = model.cost
    model.cost = 2
    return model.load()
def other(model): return model.get_cost()
