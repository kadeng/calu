try:
    import alt as store
except ImportError:
    import stars as store


def name():
    return store.__name__


def start(item: store.extra.Extra):
    item.run()
