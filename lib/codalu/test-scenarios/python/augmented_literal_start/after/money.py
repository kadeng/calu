class Money:
    def __radd__(self, other: object) -> "Money":
        return self

    def fmt(self) -> str:
        return "MONEY"


class Plain:
    def fmt(self) -> str:
        return "plain"
