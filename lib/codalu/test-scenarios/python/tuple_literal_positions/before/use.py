from typing import Literal

from shapes import First, Second as Renamed, Third


def plain(name: str) -> None:
    row = ("a, b", First(), Renamed())
    row[2].go()


def nested(a: int, b: int) -> None:
    row = (max(a, b), [Third(), Third()], Renamed(), Third())
    row[2].go()


def compared(a: int, b: int, c: int) -> None:
    row = (max(a > b, c), First(), Renamed())
    row[2].go()


def compared_both_ways(a: int, b: int, c: int) -> None:
    row = (a < b, First(), c > b, Renamed())
    row[3].go()


def unpacked(a: int, b: int, c: int) -> None:
    row = (max(a > b, c), First(), Renamed())
    _, first, second = row
    second.go()


class Holder:
    def __init__(self, a: int, b: int, c: int) -> None:
        self.row = (max(a > b, c), First(), Renamed())

    def stored(self) -> None:
        self.row[2].go()


def function() -> None:
    row = (lambda a, b: 1, First(), Renamed())
    row[2].go()


def commented() -> None:
    row = (  # x, y
        First(),
        Third(),
        Renamed(),
    )
    row[2].go()


def formatted(names: dict[str, str]) -> None:
    row = (f"{names["a, b"]}", First(), Renamed())
    row[2].go()


def literal(mark: Literal["a>b", "c"]) -> None:
    row = (mark, First(), Renamed())
    row[2].go()


def generated(rows: list[tuple[int, int, int]], b: First) -> None:
    row = (Renamed() for a, b, c in rows)
    _, second, _ = row
    second.go()
