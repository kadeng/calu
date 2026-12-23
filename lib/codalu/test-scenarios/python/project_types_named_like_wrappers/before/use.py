import typing as t

from lib import Annotated, Annotated as Marked, Foo


def project(x: Annotated[Foo]) -> None:
    x.get()


def aliased(x: Marked[Foo]) -> None:
    x.get()


def library(x: t.Annotated[Foo, "note"]) -> None:
    x.get()


def optional(x: t.Optional[Foo]) -> None:
    x.get()
