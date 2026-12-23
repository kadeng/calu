def read_renamed(point):
    return point.get_total


def read_plain(point):
    return point.total


def write_renamed(point):
    point.set_total = 1


def write_plain(point):
    point.total = 1
