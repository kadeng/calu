"""Uses of common names on values without a written type."""

import os
from collections.abc import Callable
from typing import Any

from _typeshed import SupportsRead
from remotelib import Client, connect
from shop import store
from shop.store import Box, Database, Replica, Row, Settings


def literal() -> None:
    a = {"x": 1}
    a.get("literal dict")


def library_value() -> None:
    a = os.environ.copy()
    a.get("library dict")


def installed_package() -> None:
    with_client = connect()
    with_client.get("client")


def nothing_known(a) -> None:
    a.get("no type")


def partly_known(a: "dict[str, int] | Any") -> None:
    a.get("partly known")


def database_in_a_dict() -> None:
    all_of = {"main": Database("a")}
    all_of["main"].get("database")


def copy_in_a_list() -> None:
    copies = [Replica("b") for _ in range(3)]
    copies[0].get("replica")


def either(flag: bool) -> None:
    one = [Database("a") if flag else Client()]
    one[0].get("either")


def below_dict() -> None:
    kept = [Settings()]
    kept[0].get("settings")


def by_shape(source: SupportsRead[bytes]) -> None:
    source.read(1)


def from_a_file() -> None:
    files = [open(os.devnull, "rb")]
    files[0].read(1)


def sizes() -> None:
    rows, boxes = [Row()], [Box()]
    print(rows[0].size)
    print(boxes[0].size)


def called_values(
    text: Callable[[str], str], base: Callable[[str], Database], any_: Any, runner: bool
) -> None:
    text("returns text")
    base("returns a database")
    any_("returns anything")
    run = store.run if runner else str
    run("function")


def local_name() -> None:
    run = len([1])
    print(run)
