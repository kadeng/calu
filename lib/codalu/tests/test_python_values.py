"""Check how Python value types affect caller selection.

The scenarios compare the same temporary project under four indexing modes.
The worker parses the source without executing any example.
"""

from scenario import Scenario


class Values(Scenario):
    """Guard against exclusions that are only true of one possible value."""

    def test_contextmanager_results(self):
        """The name after as has the yield type, even with an aliased decorator."""
        source = """from contextlib import contextmanager as managed, asynccontextmanager
from collections.abc import Iterator, AsyncGenerator
class Writer:
    def send(self): pass
class Reader:
    def send(self): pass
@managed
def writer() -> Iterator[Writer]:
    yield Writer()
@asynccontextmanager
async def reader() -> AsyncGenerator[Reader, None]:
    yield Reader()
def upload():
    with writer() as dst: dst.send()
async def download():
    async with reader() as src: src.send()
"""
        target = "app.Writer.send"
        result = self.compare(
            {"app.py": source}, {"app.py": source.replace("pass", "return 1", 1)}, [target]
        )
        self.assert_calls(
            result, target, [("app.upload", "reaches"), ("app.download", "ruled_out")]
        )

    def test_context_manager_tuple(self):
        """Unpack a context manager's entry result by position, keeping the two uses distinct."""
        source = """from typing import ContextManager
class Left:
    def emit(self): pass
class Right:
    def emit(self): pass
def use(pair: ContextManager[tuple[Left, Right]]):
    with pair as (a, b):
        a.emit()
        b.emit()
"""
        target = "app.Right.emit"
        result = self.compare(
            {"app.py": source}, {"app.py": source.replace("pass", "return 1")}, [target]
        )
        self.assertEqual(result.answers(target, expression="a.emit"), {"app.use": "ruled_out"})
        self.assertEqual(result.answers(target, expression="b.emit"), {"app.use": "reaches"})

    def test_closing_returns_argument(self):
        """The value in the with block is the object passed to closing or aclosing."""
        source = """from contextlib import closing, aclosing
class Session:
    def send(self): pass
    def close(self): pass
    async def aclose(self): pass
def plain(s: Session):
    with closing(s) as connection: connection.send()
async def task(s: Session):
    async with aclosing(s) as connection: connection.send()
"""
        send, close = "app.Session.send", "app.Session.aclose"
        result = self.compare(
            {"app.py": source}, {"app.py": source.replace("pass", "return 1")}, [send, close]
        )
        self.assert_calls(result, send, [("app.plain", "reaches"), ("app.task", "reaches")])
        self.assert_calls(result, close, [("app.task", "reaches")])

    def test_tuple_iteration(self):
        """Loops over tuples must consider every slot. Destructuring keeps the slot number."""
        source = """class A:
    def show(self): pass
class B:
    def show(self): pass
def loop(pair: tuple[A, B]):
    for item in pair: item.show()
def comprehension(pair: tuple[A, B]): return [v.show() for v in pair]
def direct(pair: tuple[A, B]):
    first, last = pair
    first.show()
    last.show()
"""
        target = "app.B.show"
        result = self.compare(
            {"app.py": source}, {"app.py": source.replace("pass", "return 1")}, [target]
        )
        self.assertEqual(result.answers(target, expression="item.show"), {"app.loop": "reaches"})
        self.assertEqual(
            result.answers(target, expression="v.show"), {"app.comprehension": "reaches"}
        )
        self.assertEqual(
            result.answers(target, expression="first.show"), {"app.direct": "ruled_out"}
        )
        self.assertEqual(result.answers(target, expression="last.show"), {"app.direct": "reaches"})

    def test_async_iteration(self):
        """When both protocols exist, use the one selected by the loop syntax."""
        source = """from collections.abc import Iterator, AsyncIterator
class A:
    def show(self): pass
class B:
    def show(self): pass
class Rows:
    def __iter__(self) -> Iterator[A]: yield A()
    async def __aiter__(self) -> AsyncIterator[B]: yield B()
def plain(rows: Rows):
    for item in rows: item.show()
async def task(rows: Rows):
    async for item in rows: item.show()
"""
        target = "app.B.show"
        result = self.compare(
            {"app.py": source}, {"app.py": source.replace("pass", "return 1")}, [target]
        )
        self.assert_calls(result, target, [("app.plain", "ruled_out"), ("app.task", "reaches")])

    def test_free_function_and_receiver(self):
        """A concrete instance can't be the homonymous function, but a callback might be."""
        source = """from typing import Any, Callable, Protocol
from contextlib import asynccontextmanager
from collections.abc import AsyncGenerator
class Running:
    def status(self): return 0
class Job(Protocol):
    def __call__(self): ...
@asynccontextmanager
async def running() -> AsyncGenerator[Running]: yield Running()
async def active():
    async with running() as run: return run.status()
def typed(run: Running): return run.status()
def callback(run: Callable): return run()
def uncertain(run: Any): return run
def either(run: Running | Any): return run
def protocol(run: Job): return run()
"""
        target = "job.run"
        result = self.compare(
            {"main.py": source, "job.py": "def run(): pass"},
            {"job.py": "def run(): return 1"},
            [target],
        )
        self.assertEqual(
            result.answers(target, expression="run"),
            {
                "main.active": "ruled_out",
                "main.typed": "ruled_out",
                "main.callback": "unknown",
                "main.uncertain": "unknown",
                "main.either": "unknown",
                "main.protocol": "unknown",
            },
        )

    def test_dictionary_receivers(self):
        """Keep possible dictionary overrides, excluding an unrelated class's method."""
        source = """from typing import Any
class Store:
    def get(self, name): return None
class Cache(dict):
    def get(self, name): return None
def fetch(d: dict[str, Any]): return d.get("item")
def dynamic(d: Any): return d.get("item")
def either(d: dict | Store): return d.get("item")
"""
        store, cache = "app.Store.get", "app.Cache.get"
        result = self.compare(
            {"app.py": source},
            {"app.py": source.replace("return None", "return 1")},
            [store, cache],
        )
        self.assertEqual(
            result.answers(store, kind="call"),
            {"app.fetch": "ruled_out", "app.dynamic": "unknown", "app.either": "reaches"},
        )
        for owner in ("app.fetch", "app.either"):
            self.assertIn(
                result.answers(cache, kind="call")[owner], {"reaches", "unknown", "covered"}
            )
