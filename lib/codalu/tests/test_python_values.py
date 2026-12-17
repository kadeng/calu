"""Check how Python value types affect caller selection.

The scenarios compare the same temporary project under four indexing modes.
The worker parses the source without executing any example.
"""

from scenario import Scenario


class Values(Scenario):
    """Guard against exclusions that are only true of one possible value."""

    def test_parameterized_constructors(self):
        """Follow a class subscription through an import, a call, and the result's method."""
        files = {
            "model.py": """from typing import Generic, Protocol, TypeVar
class Receiver(Protocol):
    def note(self, text: str) -> None: ...
class Listener:
    def note(self, text: str) -> None: pass
class Queue[T]:
    def __init__(self, listener: Receiver): self.sink = listener
    def put(self, value: T): self.sink.note(str(value))
T = TypeVar('T')
class Box(Generic[T]):
    def __init__(self, value: T): self.value = value
    def put(self, value: T): self.value = value
""",
            "app.py": """import model
from model import Queue as Work, Listener

def build():
    work = Work[dict[str, model.Box[int]]](Listener())
    work.put({})
    box = model.Box[int](1)
    box.put(2)
    return work
""",
        }
        queue, box = "model.Queue.__init__", "model.Box.__init__"
        listener, contract = "model.Listener.note", "model.Receiver.note"
        edits = {"app.py": files["app.py"].replace("(Listener())", "(other)")}
        r = self.compare(
            files,
            edits,
            [queue, box, "model.Queue.put", "model.Box.put", listener],
            inspect=["app.build"],
        )
        for old in (True, False):
            for target, expr in [
                (queue, "Work[dict[str, model.Box[int]]]"),
                (box, "model.Box[int]"),
            ]:
                (site,) = r.sites(target, old=old, kind="construct", expression=expr)
                self.assertEqual(site["answer"], "reaches")
                self.assertEqual(site["owner"], "app.build")
            for target, expr in [("model.Queue.put", "work.put"), ("model.Box.put", "box.put")]:
                self.assertEqual(
                    r.answers(target, expression=expr, old=old), {"app.build": "reaches"}
                )
        for old, expected_check in [(True, "compatibility"), (False, "potential")]:
            (ob,) = [
                o
                for o in r.bindings[old]["obligations"]
                if (o["implementation"], o["declaration"]) == (listener, contract)
            ]
            self.assertEqual(ob["check"], expected_check)
        self.assertIn(
            (listener, contract),
            {(o["implementation"], o["declaration"]) for o in r.diff["removed_obligations"]},
        )
        definition_ids = {
            d["id"] for c in r.callees["app.build"]["callees"] for d in c["definitions"]
        }
        self.assertTrue(
            {"model.Queue", "model.Box", "model.Queue.put", "model.Box.put"} <= definition_ids
        )

    def test_class_subscription_hook(self):
        """A class can supply another callable for C[T]. Keep its construction uncertain."""
        before = """class Factory[T]:
    def __class_getitem__(cls, ty): return alternate
    def __init__(self): pass
def make(): return Factory[int]()
"""
        target = "app.Factory.__init__"
        r = self.compare(
            {"app.py": before}, {"app.py": before.replace("pass", "self.ready = True")}, [target]
        )
        self.assertEqual(r.answers(target, kind="construct"), {"app.make": "unknown"})

    def test_value_call_candidates(self):
        """Under the Operation rule, __call__ reports typed calls and selectors only."""
        source = """from typing import Any
class Logger:
    def __call__(self, msg, *, detail=None): pass
class Writer:
    def log(self, msg): pass
    @property
    def logger(self) -> Logger: return Logger()
def standard(values: list[int]):
    values.append(1)
    return len(values), str(values)
def local(len: Logger): len("event", detail=1)
def display(writer: Writer):
    writer.log("ok")
    writer.logger("ok", detail=1)
def uncertain(fn: Any, extra):
    fn()
    fn("hello")
    fn("hello", detail=42)
    fn(1, 2, 3)
    fn(*extra)
    fn(**extra)
"""
        target = "app.Logger.__call__"
        r = self.compare(
            {"app.py": source}, {"app.py": source.replace("detail=None", "detail")}, [target]
        )
        for old in (True, False):
            self.assertEqual(r.sites(target, owner="app.standard", old=old), [])
            self.assertEqual(
                r.answers(target, expression="len", kind="call", old=old), {"app.local": "reaches"}
            )
            self.assertEqual(r.sites(target, expression="writer.log", old=old), [])
            self.assertEqual(
                r.answers(target, expression="writer.logger", kind="call", old=old),
                {"app.display": "reaches"},
            )
            self.assertEqual(r.sites(target, expression="fn", old=old), [])
            self.assertIn("app.Writer.logger", r.answers(target, kind="select", old=old))

    def test_operation_decorators_metaclasses_and_globals(self):
        """Operation __call__ tracks callable decorators, metaclasses and typed globals."""
        files = {
            "ops.py": """class Cached:
    def __init__(self, fn): self.fn = fn
    def __call__(self, *a): return self.fn(*a)
class Meta(type):
    def __call__(cls, *a): return super().__call__(*a)
class Console:
    def __call__(self, msg: str) -> None: pass
console = Console()
""",
            "app.py": """from ops import Cached, Meta, console
@Cached
def compute(x: int) -> int: return x + 1
class Widget(metaclass=Meta):
    pass
def main() -> int:
    console("hi")
    w = Widget()
    return compute(5)
""",
        }
        r = self.compare(
            files,
            {"ops.py": files["ops.py"].replace("pass", "return None")},
            ["ops.Cached.__call__", "ops.Meta.__call__", "ops.Console.__call__"],
        )
        self.assertEqual(
            r.answers("ops.Cached.__call__", expression="compute", kind="call"),
            {"app.main": "reaches"},
        )
        self.assertIn("app", r.answers("ops.Cached.__call__", kind="decorate"))
        self.assertEqual(
            r.answers("ops.Meta.__call__", expression="Widget", kind="construct"),
            {"app.main": "reaches"},
        )
        self.assertEqual(
            r.answers("ops.Console.__call__", expression="console", kind="call"),
            {"app.main": "reaches"},
        )

    def test_constructor_arity(self):
        """Keep explicit class evidence, metaclasses, spreads and compatible factories."""
        source = """class Pair:
    def __init__(self, a, b): pass
class Special(metaclass=Factory):
    def __init__(self, a, b): pass
def invoke(make, args, cls: type[Pair]):
    make()
    make(1)
    make(1, b=2)
    make(*args)
    cls()
    Alias = Pair
    Alias()
"""
        pair, special = "app.Pair.__init__", "app.Special.__init__"
        r = self.compare(
            {"app.py": source}, {"app.py": source.replace("a, b", "a, b=0")}, [pair, special]
        )
        for old, factories in [(True, 2), (False, 3)]:
            self.assertCountEqual(
                [s["expression"] for s in r.sites(pair, old=old, kind="construct")],
                ["cls", "Alias"] + ["make"] * factories,
            )
            self.assertEqual(len(r.sites(special, old=old, expression="make")), 4)

    def test_construction_through_values(self):
        """Calling an ordinary instance differs from invoking a factory or a class value."""
        source = """from typing import Callable
class Log:
    def __init__(self): pass
class Action:
    def __call__(self): return 1
class Child(Action):
    def __call__(self): return super().__call__()
def run(action: Action, make: Callable[[], Log], other):
    action()
    make()
    other()
    cls = Log
    cls()
"""
        target = "app.Log.__init__"
        r = self.compare({"app.py": source}, {"app.py": source.replace("pass", "return")}, [target])
        self.assertEqual(
            {s["expression"] for s in r.sites(target, kind="construct")}, {"make", "other", "cls"}
        )

    def test_bound_method_or_function(self):
        """A dictionary method can't be the project function. A callback field still can."""
        source = """def get(key): return key
class Box:
    def get(self, key): return key
class Callback:
    def __init__(self): self.get = get
def load(a: dict, b: Box, c: Callback, d):
    return a.get(1), b.get(1), c.get(1), d.get(1)
"""
        target = "app.get"
        r = self.compare(
            {"app.py": source}, {"app.py": source.replace("return key", "return 0", 1)}, [target]
        )
        self.assertEqual(
            {s["expression"]: s["answer"] for s in r.sites(target, kind="call")},
            {"a.get": "ruled_out", "b.get": "ruled_out", "c.get": "unknown", "d.get": "unknown"},
        )

    def test_recursive_assignment(self):
        """A cycle keeps other assignments visible. Moved witnesses use the new line."""
        source = """from typing import Protocol
class Sink(Protocol):
    def send(self): ...
class Writer:
    def send(self): pass
def use(sink: Sink): sink.send()
def run(writer: Writer):
    writer = writer.copy()
    use(writer)
    writer.send()
"""
        target = "app.Writer.send"
        r = self.compare({"app.py": source}, {"app.py": "\n\n" + source}, [target])
        for old in (True, False):
            self.assertEqual(
                r.answers(target, expression="writer.send", old=old), {"app.run": "reaches"}
            )
            (row,) = r.bindings[old]["obligations"]
            self.assertEqual(row["witnesses"][0]["location"]["line"], 9 if old else 11)

    def test_transfer_depth(self):
        """A deep container must leave a gap and preserve a simpler hand-over in the same file."""
        deep = "list[" * 14 + "Sink" + "]" * 14
        template = """from typing import Protocol
class Sink(Protocol):
    def emit(self): ...
class Writer:
    def emit(self): pass
class Logger:
    def emit(self): pass
def ordinary(x: Sink): pass
def install(xs: DEPTH): pass
ordinary(Writer())
def start(items: GIVEN): install(items)
"""
        before = template.replace("DEPTH", deep).replace("GIVEN", deep.replace("Sink", "Logger"))
        after = template.replace("DEPTH", "list[Sink]").replace("GIVEN", "list[Logger]")
        r = self.compare(
            {"app.py": before}, {"app.py": after}, ["app.Logger.emit"], gaps=["app.py"]
        )
        self.assertIn("budget", r.bindings[True]["coverage_gaps"][0]["cause"])
        self.assertEqual(r.bindings[False]["coverage_gaps"], [])
        self.assertIn(("app.Writer.emit", "app.Sink.emit"), r.obligations(old=True))
        self.assertIn(("app.Logger.emit", "app.Sink.emit"), r.obligations())

    def test_dataclass_post_init(self):
        """Follow generated initializers, including inherited ones, through an alias."""
        source = """from dataclasses import dataclass as record
@record(frozen=True)
class Record:
    number: int
    def __post_init__(self): pass
class Child(Record): pass
@record(frozen=True, init=False)
class Inherited(Record): pass
@record(frozen=True)
class Own(Record):
    def __init__(self): pass
"""
        use = """from entry import Record as Row, Child, Inherited, Own
def direct(): return Row(1)
def inherited(): return Child(1)
def disabled_subclass(): return Inherited(1)
def manual(): return Own()
"""
        target = "entry.Record.__post_init__"
        result = self.compare(
            {"entry.py": source, "app.py": use},
            {"entry.py": source.replace("frozen=True", "frozen=True, init=False", 1)},
            [target],
            inspect=["app.direct"],
        )
        self.assertEqual(
            result.answers(target, old=True, kind="implicit"),
            {
                "app.direct": "reaches",
                "app.inherited": "reaches",
                "app.disabled_subclass": "reaches",
            },
        )
        self.assertEqual(result.sites(target, kind="implicit"), [])
        self.assertIn(target, result.diff["candidates"])
        self.assertIn(
            {"name": "entry.Record().__post_init__", "old": target, "new": None},
            result.diff["bindings"],
        )
        (row,) = result.callees["app.direct"]["callees"]
        self.assertEqual([d["id"] for d in row["definitions"]], ["entry.Record"])

    def test_dataclass_decorator_lookup(self):
        """Distinguish a real decorator with a runtime flag from a same-named local one."""
        source = """import dataclasses
def dataclass(c): return c
@dataclass
class Local:
    def __post_init__(self): pass
@dataclasses.dataclass(init=ENABLED)
class Item:
    def __post_init__(self): pass
def local(): return Local()
def make(): return Item()
"""
        target, local = "app.Item.__post_init__", "app.Local.__post_init__"
        result = self.compare(
            {"app.py": source},
            {"app.py": source.replace("init=ENABLED", "slots=True")},
            [target, local],
            inspect=["app.make"],
        )
        self.assertEqual(result.sites(local, kind="implicit"), [])
        self.assertEqual(result.answers(target, old=True, kind="implicit"), {"app.make": "unknown"})
        self.assertEqual(result.answers(target, kind="implicit"), {"app.make": "reaches"})
        (call,) = result.callees["app.make"]["callees"]
        self.assertEqual({d["id"] for d in call["definitions"]}, {"app.Item", target})

    def test_callback_table(self):
        """Keep registrations and indirect uses separate when an entry changes target."""
        lib = """def local(): pass
def remote(): pass
def backup(): pass
"""
        table = """from storage import local as save, remote, backup
actions: dict = {"save": save, "backup": backup}
"""
        use = """import menu
from menu import actions as choices
def by_name(name): return menu.actions[name]()
def by_alias(): return choices["save"]()
def shadow(choices): return choices["save"]()
def other(): return other_table["save"]()
"""
        local, remote, backup = "storage.local", "storage.remote", "storage.backup"
        result = self.compare(
            {"storage.py": lib, "menu.py": table, "app.py": use},
            {"menu.py": table.replace('"save": save', '"save": remote')},
            [local, remote, backup],
            inspect=["app.by_name"],
        )
        self.assertIn(
            {"name": 'menu.actions["save"]', "old": local, "new": remote},
            result.diff["bindings"],
        )
        self.assertTrue({local, remote} <= set(result.diff["candidates"]))
        possible = [("app.by_name", "unknown"), ("app.by_alias", "unknown")]
        self.assert_calls(result, local, possible, old=True)
        self.assert_calls(result, local, [])
        self.assert_calls(result, remote, possible)
        self.assert_calls(result, remote, [], old=True)
        self.assert_calls(result, backup, possible)
        self.assertEqual(result.answers(remote, kind="reference"), {"menu": "reaches"})
        calls = result.callees["app.by_name"]["callees"]
        (row,) = [c for c in calls if c["expression"] == "menu.actions[name]"]
        self.assertEqual({d["id"] for d in row["definitions"]}, {remote, backup})

    def test_unresolved_constructor(self):
        """An unindexed facade may supply the class, so construction stays a candidate."""
        source = "class Store:\n    def __init__(self): pass"
        use = "from external import Store\ndef setup(): return Store()"
        target = "storage.Store.__init__"
        result = self.compare(
            {"storage.py": source, "app.py": use},
            {"storage.py": source.replace("pass", "self.ready = True")},
            [target],
        )
        self.assertEqual(result.answers(target, kind="construct"), {"app.setup": "unknown"})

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
        self.assertEqual(
            result.answers(cache, kind="call"),
            {"app.fetch": "unknown", "app.dynamic": "unknown", "app.either": "unknown"},
        )

    def test_builtin_subclass_property_keeps_free_function(self):
        """A dict subclass replacing get prevents ruling out dict.get for a free function."""
        source = """def get(key): return key
class HookDict(dict):
    @property
    def get(self): return get
def fetch(d: dict): return d.get("k")
"""
        target = "app.get"
        result = self.compare(
            {"app.py": source},
            {"app.py": source.replace("return key", "return 0")},
            [target],
        )
        self.assertEqual(result.answers(target, kind="call"), {"app.fetch": "unknown"})

    def test_class_as_value_and_generic_alias_constructors(self):
        """Track self.cls(), class values, None fallbacks and generic aliases."""
        files = {
            "types_mod.py": """from typing import Generic, TypeVar
T = TypeVar("T")
class ChangeQueue(Generic[T]):
    def __init__(self, x=0): pass
    def push(self, item): pass
StrQueue = ChangeQueue[str]
class Mailer:
    def send(self): pass
MailerList = list[Mailer]
""",
            "app.py": """from collections import defaultdict
from dataclasses import dataclass, field
from functools import partial
from types_mod import ChangeQueue, StrQueue, MailerList

class Point:
    def __init__(self, x=0): pass
    @staticmethod
    def helper(): return 1

class Factory:
    def __init__(self, cls: type[Point]):
        self.cls: type[Point] = cls
    def make(self):
        return self.cls(1)

@dataclass
class Box:
    item: Point = field(default_factory=Point)

def higher_order(rows):
    a = list(map(Point, rows))
    b = partial(Point, 5)
    c = defaultdict(Point)
    d = Point.helper()
    return a, b, c, d

def optional_fallback(flag: bool):
    cls = None
    if flag:
        from types_mod import ChangeQueue as cls
    return cls()

def use_aliases(xs: MailerList):
    q = StrQueue(1)
    q.push("a")
    return xs[0].send()
""",
        }
        point_init = "app.Point.__init__"
        queue_init = "types_mod.ChangeQueue.__init__"
        mailer_send = "types_mod.Mailer.send"
        result = self.compare(
            files,
            {"types_mod.py": files["types_mod.py"].replace("pass", "return None")},
            [point_init, queue_init, mailer_send],
        )
        self.assertEqual(
            result.answers(point_init, expression="self.cls", kind="construct"),
            {"app.Factory.make": "reaches"},
        )
        select_owners = result.answers(point_init, expression="Point", kind="select")
        self.assertEqual(select_owners.get("app.higher_order"), "reaches")
        self.assertEqual(select_owners.get("app"), "reaches")
        # Accessing Point.helper() is a Receiver site, not a constructor selection:
        # higher_order has exactly 3 select sites (map, partial, defaultdict), not 4.
        self.assertEqual(
            len(
                [
                    s
                    for s in result.sites(point_init, expression="Point", kind="select")
                    if s["owner"] == "app.higher_order"
                ]
            ),
            3,
        )
        self.assertEqual(result.sites(point_init, expression="Point", kind="reference"), [])
        self.assertEqual(
            result.answers(queue_init, expression="StrQueue", kind="construct"),
            {"app.use_aliases": "reaches"},
        )
        self.assertEqual(
            result.answers(queue_init, expression="cls", kind="construct"),
            {"app.optional_fallback": "unknown"},
        )
        self.assertEqual(
            result.answers(mailer_send, expression="xs[0].send", kind="call"),
            {"app.use_aliases": "reaches"},
        )

    def test_module_getattr_lazy_exports(self):
        """Importing a lazily exported name reaches module-level __getattr__ (PEP 562)."""
        files = {
            "pkg/__init__.py": """def __getattr__(name: str):
    if name == "Builder":
        return object
    raise AttributeError(name)
""",
            "app.py": """from pkg import Builder
import pkg
def run():
    return Builder, pkg.Other
""",
        }
        target = "pkg.__getattr__"
        result = self.compare(
            files,
            {"pkg/__init__.py": files["pkg/__init__.py"].replace("object", "int")},
            [target],
        )
        self.assertEqual(
            result.answers(target, kind="import"),
            {"app": "reaches"},
        )
        self.assertEqual(
            result.answers(target, expression="pkg.Other"),
            {"app.run": "reaches"},
        )

    def test_forwarding_and_decoration(self):
        """Track generic/named forwarders and plain/factory decorators with on_definition."""
        source = """from functools import wraps

def log_calls(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        return fn(*args, **kwargs)
    return wrapper

def retry(times: int):
    def decorate(fn):
        @wraps(fn)
        def inner(*args, **kwargs):
            return fn(*args, **kwargs)
        return inner
    return decorate

def call_with_log(fn, *args, **kwargs):
    return fn(*args, **kwargs)

def target(x: int) -> int:
    return x + 1

def proxy(*args, **kwargs):
    return target(*args, **kwargs)

@log_calls
@retry(3)
def fetch_token(user: str) -> str:
    return user

def sync_data() -> None:
    call_with_log(target, 1)

def main():
    fetch_token("a")
    sync_data()
    proxy(1)
"""
        result = self.compare(
            {"app.py": source},
            {"app.py": source.replace("return x + 1", "return x + 2")},
            [
                "app.log_calls",
                "app.log_calls.wrapper",
                "app.retry",
                "app.target",
                "app.fetch_token",
                "app.call_with_log",
            ],
        )
        # Stacked plain and factory decorators both carry on_definition naming fetch_token.
        (dec_site,) = result.sites("app.log_calls", kind="decorate")
        self.assertEqual(dec_site["answer"], "reaches")
        self.assertEqual(dec_site["on_definition"], "app.fetch_token")
        (factory_site,) = result.sites("app.retry", kind="call")
        self.assertEqual(factory_site["answer"], "reaches")
        self.assertEqual(factory_site["on_definition"], "app.fetch_token")
        # Editing the inner closure propagates to the enclosing decorator via `return wrapper`.
        self.assertEqual(
            result.answers("app.log_calls.wrapper", kind="reference"),
            {"app.log_calls": "reaches"},
        )
        # Callers of fetch_token are found directly even though @log_calls wraps it.
        self.assertEqual(result.answers("app.fetch_token", kind="call"), {"app.main": "reaches"})
        # Named forwarder (proxy) and generic forwarder selector (sync_data) both reach target.
        self.assertEqual(result.answers("app.target", kind="call"), {"app.proxy": "reaches"})
        self.assertEqual(
            result.answers("app.target", kind="reference"), {"app.sync_data": "reaches"}
        )
        # Generic forwarder callers are found directly.
        self.assertEqual(
            result.answers("app.call_with_log", kind="call"), {"app.sync_data": "reaches"}
        )

    def test_aliased_and_inline_cast_claims(self):
        """Aliased, typing_extensions, and inline cast calls emit type claims and lint."""
        source = """import typing as t
from typing import cast as mycast
from typing_extensions import cast as ext_cast

class Circle:
    def draw(self): return 1
class Square:
    def draw(self): return 0
class Holder:
    attr: Square

def aliased_mod(x):
    y = t.cast(Square, x)
    y.draw()

def aliased_from(x):
    y = mycast(Square, x)
    y.draw()

def ext_cast_call(x):
    y = ext_cast(Square, x)
    y.draw()

def inline_cast(x):
    t.cast(Square, x).draw()

def inline_kw(x):
    mycast(typ=Square, val=x).draw()

def inline_chained(x):
    mycast(Holder, x).attr.draw()

def shadowed_cast(x):
    def cast(tp, v): return v
    y = cast(Square, x)
    y.draw()
"""
        target = "app.Circle.draw"
        r = self.compare(
            {"app.py": source}, {"app.py": source.replace("return 1", "return 2")}, [target]
        )
        self.assertEqual(
            r.answers(target, kind="call"),
            {
                "app.aliased_mod": "ruled_out",
                "app.aliased_from": "ruled_out",
                "app.ext_cast_call": "ruled_out",
                "app.inline_cast": "ruled_out",
                "app.inline_kw": "ruled_out",
                "app.inline_chained": "ruled_out",
                "app.shadowed_cast": "unknown",
            },
        )
        for owner in (
            "app.aliased_mod",
            "app.aliased_from",
            "app.ext_cast_call",
            "app.inline_cast",
            "app.inline_kw",
            "app.inline_chained",
        ):
            (site,) = r.sites(target, owner=owner, kind="call")
            self.assertEqual(site["claim"]["path"], "app.py", owner)
        (shadow_site,) = r.sites(target, owner="app.shadowed_cast", kind="call")
        self.assertNotIn("claim", shadow_site)
        claim_starts = {
            d["start"] for d in r.lint["diagnostics"] if d["kind"] == "type_claim"
        }
        self.assertEqual(len(claim_starts), 6)
        self.assertNotIn(source.rindex("Square, x)\n    y.draw()\n"), claim_starts)

    def test_attribute_writes_nesting_classmethod_and_conditional(self):
        """Nested self., classmethod cls., multiline writes merge; conditional b.item taints."""
        source = """class Circle:
    def draw(self): return 1
class Square:
    def draw(self): return 0
class Box:
    def __init__(self):
        self.x = Square()
        self.y = Square()
    def setup(self):
        def init():
            self.x = Circle()
        init()
    @classmethod
    def configure(cls):
        cls.x = Circle()
    def multiline(self):
        (
            self.
            y
        ) = Circle()
    def run_self(self):
        return self.x.draw(), self.y.draw()

def conditional_external(b: Box, cond: bool):
    if cond:
        b.x = Circle()
    return b.x.draw()
"""
        circle, square = "app.Circle.draw", "app.Square.draw"
        r = self.compare(
            {"app.py": source}, {"app.py": source.replace("return 1", "return 2")}, [circle, square]
        )
        self.assertEqual(
            r.answers(circle, kind="call"),
            {"app.Box.run_self": "reaches", "app.conditional_external": "reaches"},
        )
        self.assertEqual(len(r.sites(circle, owner="app.Box.run_self", kind="call")), 2)
        self.assertEqual(
            r.answers(square, kind="call"),
            {"app.Box.run_self": "reaches", "app.conditional_external": "unknown"},
        )

    def test_pep613_and_pep604_union_type_aliases(self):
        """PEP 613 TypeAlias and PEP 604 union aliases expand on __call__ without claim lint."""
        source = """from typing import TypeAlias as TA

class Op:
    def __call__(self, x: int) -> int: return x
class Other:
    def __call__(self, x: int) -> int: return x + 1

Handler1: TA = Op | Other
Handler2 = Op | None

def use1(h: Handler1): return h(1)
def use2(h: Handler2): return h(1)
"""
        target = "app.Op.__call__"
        r = self.compare(
            {"app.py": source}, {"app.py": source.replace("return x", "return x * 2", 1)}, [target]
        )
        self.assertEqual(
            r.answers(target, kind="call"),
            {"app.use1": "reaches", "app.use2": "reaches"},
        )
        self.assertEqual(
            [d for d in r.lint["diagnostics"] if d["kind"] == "type_claim"], []
        )

    def test_dataclass_field_aliases(self):
        """Aliased dataclasses.field honors init=False, kw_only=True, and default_factory."""
        source = """import dataclasses as dc
from dataclasses import field as dc_field
from typing import Protocol

class Sink(Protocol):
    def draw(self) -> None: ...
class Circle:
    def draw(self) -> None: pass
@dc.dataclass
class Frame:
    unused: int = dc_field(init=False)
    kw: Sink = dc.field(kw_only=True)
    item: Sink = dc_field(default_factory=Circle)

Frame(kw=Circle())
"""
        target = "app.Circle.draw"
        r = self.compare(
            {"app.py": source}, {"app.py": source.replace("pass", "return None")}, [target]
        )
        (ob,) = [
            o
            for o in r.bindings[False]["obligations"]
            if (o["implementation"], o["declaration"]) == (target, "app.Sink.draw")
        ]
        self.assertEqual(ob["check"], "compatibility")
        self.assertEqual(len(ob["witnesses"]), 2)
