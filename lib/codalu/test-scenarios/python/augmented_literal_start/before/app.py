from money import Money, Plain


def number():
    total = 0
    total += Money()
    return total.fmt()


def text(items: list[Money]):
    label = ""
    for item in items:
        label += item
    return label.fmt()


class Ledger:
    def __init__(self) -> None:
        self.total = None

    def add(self, amount: Money) -> None:
        self.total += amount

    def show(self):
        return self.total.fmt()


def annotated():
    total: int = 0
    total += 1
    return total.fmt()


def parameter(total: Plain):
    total += 1
    return total.fmt()


def not_augmented():
    total = 0
    return total.fmt()
