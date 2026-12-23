from hub import LATE, shared as model


def use_renamed(x):
    return model(x)


def use_filled(x):
    return LATE(x)
