try:
    import alt as store
except ImportError:
    import stars as store


def name():
    return store.__name__
