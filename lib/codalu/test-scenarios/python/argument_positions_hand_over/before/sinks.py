from typing import Protocol


class Sink(Protocol):
    def write(self, line: str) -> None: ...
    def close(self) -> None: ...


class Target:
    def write(self, line: str) -> None: ...

    def put(self, sink: Sink, other: object = None) -> None: ...

    @classmethod
    def build(cls, sink: Sink, other: object = None) -> None: ...

    @staticmethod
    def send(sink: Sink, other: object = None) -> None: ...


class Child(Target):
    pass


def two(first: int, second: int, sink: Sink) -> None: ...
def early(sink: Sink, second: object) -> None: ...
def named(first: object, *rest: object, sink: Sink | None = None) -> None: ...


class ByClass:
    def write(self, line: str) -> None: ...


class ByChild:
    def write(self, line: str) -> None: ...


class ByInstance:
    def write(self, line: str) -> None: ...


class ToBuild:
    def write(self, line: str) -> None: ...


class ToSend:
    def write(self, line: str) -> None: ...


class ToOther:
    def write(self, line: str) -> None: ...


class AfterSpread:
    def write(self, line: str) -> None: ...


class BeforeSpread:
    def write(self, line: str) -> None: ...


class TooLate:
    def write(self, line: str) -> None: ...


class NotNamed:
    def write(self, line: str) -> None: ...
