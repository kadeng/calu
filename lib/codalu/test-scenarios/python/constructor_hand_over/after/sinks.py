from typing import Protocol


class Sink(Protocol):
    def write(self, line: str) -> None: ...
    def close(self) -> None: ...


class Base:
    def __init__(self, sink: Sink, name: str = "") -> None:
        self.sink = sink


class Middle(Base):
    pass


class Allocated:
    def __new__(cls, sink: Sink) -> "Allocated":
        return object.__new__(cls)


class Unrelated:
    def __init__(self, value: object) -> None:
        self.value = value


class BySuper:
    def write(self, line: str) -> None: ...


class ByNamedSuper:
    def write(self, line: str) -> None: ...


class ByKeyword:
    def write(self, line: str) -> None: ...


class ByClassName:
    def write(self, line: str) -> None: ...


class ByInheritedInit:
    def write(self, line: str) -> None: ...


class ByNew:
    def write(self, line: str) -> None: ...


class ToObject:
    def write(self, line: str) -> None: ...


class Masking(Base):
    def __init__(self, value: object) -> None:
        self.value = value


class Sibling(Unrelated):
    def __init__(self, sink: Sink) -> None:
        self.sink = sink


class ToMasking:
    def write(self, line: str) -> None: ...


class BySibling:
    def write(self, line: str) -> None: ...
