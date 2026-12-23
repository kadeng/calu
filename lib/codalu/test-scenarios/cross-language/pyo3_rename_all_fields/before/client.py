def renamed(point):
    return point.fooBar


def rust_name(point):
    return point.foo_bar


def explicit(point):
    return point.kept_name


def limit(limits):
    limits.MAX_SIZE = 3
