from dataclasses import dataclass as record
from typing import Protocol

OPTIONS: dict[str, bool] = {}


class Sink(Protocol):
    def write(self, line: str) -> None: ...
    def close(self) -> None: ...


class Base:
    def __init__(self, sink: Sink) -> None:
        self.sink = sink


@record
class Record:
    name: object
    sink: Sink


class Middle(Record):
    pass


@record(kw_only=True)
class Named:
    sink: Sink


@record
class Masking(Base):
    value: object


@record(init=False)
class Plain(Base):
    value: object


@record(**OPTIONS)
class Open(Base):
    value: object


class BySuper:
    def write(self, line: str) -> None: ...


class ByKeyword:
    def write(self, line: str) -> None: ...


class ByClassName:
    def write(self, line: str) -> None: ...


class ByInherited:
    def write(self, line: str) -> None: ...


class ByConstruction:
    def write(self, line: str) -> None: ...


class ByPostInit:
    def write(self, line: str) -> None: ...


class KeywordOnly:
    def write(self, line: str) -> None: ...


class PastPlain:
    def write(self, line: str) -> None: ...


class Uncertain:
    def write(self, line: str) -> None: ...


class ToMasking:
    def write(self, line: str) -> None: ...


class ToMaskingByName:
    def write(self, line: str) -> None: ...


class ToMaskingObject:
    def write(self, line: str) -> None: ...


class ToName:
    def write(self, line: str) -> None: ...
