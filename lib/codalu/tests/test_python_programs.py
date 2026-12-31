"""Compare Python programs where a caller and a callback live in different units.

The programs are source strings in the test or checked-in projects below
``lib/codalu/test-scenarios/python``. The helpers ``edit`` and ``edit_scenario``
compile them to check their syntax; ``compare_scenario`` does not. Scenario then
writes a temporary checkout and runs local codalu workers. The programs don't run.
"""

from scenario import Scenario, load_scenario, load_scenario_pair


class PythonPrograms(Scenario):
    """Change one fragment and check the effect on the rest of the program."""

    def edit(self, files, path, old, new, *targets, **options):
        """Check Python syntax and compare this edit in four fresh worker processes.

        Args:
            files: Python source texts keyed by their temporary checkout paths.
            path: The one file to change.
            old: A unique fragment of the original file.
            new: The replacement text.
            *targets: Qualified names whose callers to inspect.
            **options: Further arguments to Scenario.compare.

        Returns:
            The paired worker replies after the four runs agree.
        """
        self.assertEqual(files[path].count(old), 1)
        changed = files[path].replace(old, new)
        for name, source in files.items():
            compile(source, name, "exec")
        compile(changed, path, "exec")
        return self.compare(files, {path: changed}, targets, **options)

    def edit_scenario(self, name, *targets, **options):
        """Check Python syntax of a ``before/`` + ``after/`` scenario and compare all four modes.

        Args:
            name: Scenario path relative to ``lib/codalu/test-scenarios``.
            *targets: Qualified names whose callers to inspect.
            **options: Further arguments to Scenario.compare.

        Returns:
            The paired worker replies after the four runs agree.
        """
        before, edits = load_scenario_pair(name)
        for rel, source in before.items():
            if rel.endswith(".py"):
                compile(source, rel, "exec")
        for rel, source in edits.items():
            if source is not None and rel.endswith(".py"):
                compile(source, rel, "exec")
        return self.compare(before, edits, targets, **options)

    def test_function_registry(self):
        """Review both registrations and flag the call through the known literal table."""
        files = {
            "encoders.py": "def decimal(n: int) -> str: return str(n)",
            "ui.py": """from encoders import decimal
FORMATS = {"count": decimal}
def register(table): table.setdefault("amount", decimal)
def display(value, kind): return FORMATS[kind](value)
""",
        }
        target = "encoders.decimal"
        result = self.edit(files, "encoders.py", "str(n)", "f'{n:,}'", target)
        self.assertEqual(
            result.answers(target, kind="reference"),
            {"ui": "reaches", "ui.register": "reaches"},
        )
        self.assert_calls(result, target, [("ui.display", "unknown")])
        (call,) = result.sites(target, owner="ui.display")
        self.assertIn("ui.FORMATS", call["reason"])

    def test_returned_callback(self):
        """Selecting a different function changes one factory and leaves its user alone."""
        files = {
            "codes.py": """def short(name): return name[:3]
def full(name): return name
""",
            "app.py": """from codes import short, full
from collections.abc import Callable
def formatter() -> Callable[[str], str]: return short
def label(name): return formatter()(name)
""",
        }
        short, full = "codes.short", "codes.full"
        result = self.edit(files, "app.py", "return short", "return full", short, full)
        self.assertEqual(result.diff["candidates"], ["app.formatter"])
        for old, target in [(True, short), (False, full)]:
            self.assertEqual(
                result.answers(target, old=old, kind="reference"),
                {"app.formatter": "reaches"},
            )
            self.assertFalse(result.sites(target, old=not old, kind="reference"))

    def test_closure_uses_captured_parameter(self):
        """Resolve the captured receiver in its enclosing function's scope."""
        target = "store.Archive.write"
        result = self.edit_scenario(
            "python/closure_uses_captured_parameter", target, inspect=["runner.make_worker.process"]
        )
        self.assert_calls(
            result,
            target,
            [
                ("runner.make_worker.process", "reaches"),
                ("runner.make_logger.process", "ruled_out"),
            ],
        )
        calls = result.callees["runner.make_worker.process"]["callees"]
        self.assertEqual([d["id"] for c in calls for d in c["definitions"]], [target])

    def test_shadowed_import_in_nested_function(self):
        """A local function replaces the import only in its enclosing scope."""
        files = {
            "utils.py": "def normalize(text): return text.strip()",
            "ui.py": """from utils import normalize
def pretty(text):
    def normalize(value): return value.upper()
    return normalize(text)
def raw(text): return normalize(text)
""",
        }
        target = "utils.normalize"
        result = self.edit(files, "utils.py", ".strip()", ".lower()", target)
        self.assert_calls(result, target, [("ui.pretty", "ruled_out"), ("ui.raw", "reaches")])

    def test_lambda_parameter_shadows_import(self):
        """A lambda argument named like an import can be any callback."""
        files = {
            "formatting.py": "def render(n): return str(n)",
            "app.py": """from formatting import render
def try_all(options, n): return list(map(lambda render: render(n), options))
def format_all(numbers): return list(map(lambda n: render(n), numbers))
""",
        }
        target = "formatting.render"
        result = self.edit(files, "formatting.py", "str(n)", "repr(n)", target)
        self.assert_calls(
            result, target, [("app.try_all", "unknown"), ("app.format_all", "reaches")]
        )

    def test_method_skips_class_locals(self):
        """A bare name in a method sees the module even when a class member has that name."""
        files = {
            "text.py": "def format_value(value): return repr(value)",
            "ui.py": """from text import format_value
class Renderer:
    @staticmethod
    def format_value(x): return str(x)
    example = format_value(0)
    def render(self, value): return format_value(value)
    def preview(self, value): return self.format_value(value)
""",
        }
        target = "text.format_value"
        result = self.edit(files, "text.py", "repr(value)", "str(value)", target)
        self.assertEqual(
            result.answers(target, expression="format_value"),
            {
                "ui": "ruled_out",
                "ui.Renderer.render": "reaches",
            },
        )

    def test_nested_callback_decorator(self):
        """A decorator created inside a factory runs when that factory executes."""
        files = {
            "metrics.py": "def count_calls(fn): return fn",
            "worker.py": """from metrics import count_calls
def handler(prefix):
    @count_calls
    def handle(item): return prefix + item
    return handle
""",
        }
        target = "metrics.count_calls"
        result = self.edit(files, "metrics.py", "return fn", "return lambda x: fn(x)", target)
        self.assertEqual(result.answers(target, kind="decorate"), {"worker.handler": "reaches"})

    def test_decorator_added(self):
        """Adding a decorator changes the contract of the decorated function."""
        target, decorator = "jobs.work", "metrics.measured"
        result = self.edit_scenario("python/decorator_added", target, decorator)
        change = next(u for u in result.diff["units"] if u["id"] == target)
        self.assertFalse(change["old"]["unit"].get("decorators"))
        self.assertEqual(change["new"]["unit"]["decorators"], ["measured"])
        self.assert_calls(result, target, [("app.run", "reaches")])
        self.assertFalse(result.sites(decorator, old=True, kind="decorate"))
        (site,) = result.sites(decorator, kind="decorate")
        self.assertEqual(
            (site["owner"], site["on_definition"], site["answer"]), ("jobs", target, "reaches")
        )

    def test_decorator_factory_arguments(self):
        """Keep the decorator factory, the policy call and the chosen handler separate."""
        files = {
            "events.py": """def policy(): return 10
def listen(*, limit, on_error): return lambda fn: fn
def recover(error): return None
""",
            "app.py": """from events import listen, policy, recover
@listen(limit=policy(), on_error=recover)
def sync(): pass
""",
        }
        factory, policy, callback = "events.listen", "events.policy", "events.recover"
        result = self.edit(files, "events.py", "return 10", "return 15", factory, policy, callback)
        for target, kind in [(factory, "call"), (policy, "call"), (callback, "reference")]:
            (site,) = result.sites(target, kind=kind)
            self.assertEqual(
                (site["owner"], site["on_definition"], site["answer"]),
                ("app", "app.sync", "reaches"),
            )

    def test_bound_decorator(self):
        """The object supplying the decorator distinguishes two registries."""
        target = "registry.Incoming.record"
        result = self.edit_scenario("python/bound_decorator", target)
        self.assertCountEqual(
            [(s["on_definition"], s["answer"]) for s in result.sites(target, kind="decorate")],
            [("events.received", "reaches"), ("events.sent", "ruled_out")],
        )

    def test_stacked_decorators(self):
        """A cache on top of an opaque wrapper cannot restore the original return type."""
        target = "service.Live.send"
        result = self.edit_scenario("python/stacked_decorators", target)
        self.assert_calls(
            result, target, [("app.publish", "unknown"), ("app.simulate", "ruled_out")]
        )

    def test_calls_in_decorator_objects(self):
        """``@registry().register`` uses ``registry``, and ``@width.setter`` no property."""
        target, other, width = "plugins.registry", "plugins.other", "named.Size.width"
        result = self.edit_scenario("python/calls_in_decorator_objects", target, other, width)
        self.assert_calls(result, target, [("named", "reaches")] * 3 + [("inner.build", "reaches")])
        self.assert_calls(result, other, [("inner.unrelated", "reaches")])
        self.assertEqual(result.sites(width), [])

    def test_static_and_class_factories(self):
        """Preserve declared results across classmethod and staticmethod wrappers."""
        files = {
            "store.py": """class Record:
    def persist(self): return True
    @classmethod
    def empty(cls) -> 'Record': return cls()
    @staticmethod
    def copy(record: 'Record') -> 'Record': return record
""",
            "app.py": """from store import Record
def initialize(): return Record.empty().persist()
def clone(item: Record): return Record.copy(item).persist()
""",
        }
        target = "store.Record.persist"
        result = self.edit(files, "store.py", "True", "False", target)
        self.assert_calls(result, target, [("app.initialize", "reaches"), ("app.clone", "reaches")])

    def test_accessor_lifetime(self):
        """Changing the deleter affects deletions, while reads and writes keep separate owners."""
        read, write, delete = "models.Draft.title", "models.Draft.title#2", "models.Draft.title#3"
        result = self.edit_scenario("python/accessor_lifetime", read, write, delete)
        self.assertEqual(result.diff["candidates"], [delete])
        for target, owner in [(read, "ui.view"), (write, "ui.rename"), (delete, "ui.clear")]:
            self.assertEqual(result.answers(target, path="ui.py"), {owner: "reaches"})

    def test_augmented_assignment(self):
        """Incrementing a property reads the previous value and writes the new one."""
        files = {
            "models.py": """class Counter:
    def __init__(self): self._count = 0
    @property
    def count(self) -> int: return self._count
    @count.setter
    def count(self, n: int): self._count = n
""",
            "app.py": """from models import Counter
def record(c: Counter): c.count += 1
def reset(c: Counter): c.count = 0
""",
        }
        getter, setter = "models.Counter.count", "models.Counter.count#2"
        result = self.edit(
            files, "models.py", "return self._count", "return abs(self._count)", getter, setter
        )
        self.assertEqual(result.answers(getter, path="app.py"), {"app.record": "reaches"})
        self.assertEqual(
            result.answers(setter, path="app.py"), {"app.record": "reaches", "app.reset": "reaches"}
        )

    def test_property_returns_callable(self):
        """A callback can come from the declared result of a property in another module."""
        files = {
            "policy.py": """class Clean:
    def __call__(self, value): return value.strip()
class Config:
    @property
    def filter(self) -> Clean: return Clean()
""",
            "app.py": """from policy import Config
def display(config: Config, value: str): return config.filter(value)
""",
        }
        prop, callback = "policy.Config.filter", "policy.Clean.__call__"
        result = self.edit(files, "policy.py", "strip()", "lower()", prop, callback)
        for target in (prop, callback):
            self.assertEqual(
                result.answers(target, expression="config.filter"), {"app.display": "reaches"}
            )

    def test_documented_callback_protocol(self):
        """A promise on __call__ covers the generic user, and a request reveals who chose it."""
        target = "formatting.Decimal.__call__"
        declaration = "engine.Render.__call__"
        result = self.edit_scenario(
            "python/documented_callback_protocol", target, declaration, selectors=True
        )
        self.assertEqual(result.diff["candidates"], [declaration])
        self.assertEqual(result.answers(target, expression="render"), {"engine.label": "covered"})
        self.assertEqual(result.answers(target, expression="style"), {"app.preview": "reaches"})
        self.assertEqual(
            result.answers(target, path="app.py", kind="select"), {"app.report": "reaches"}
        )
        self.assertIn((target, declaration), result.obligations())
        self.assertIn(("formatting.Debug.__call__", declaration), result.obligations())
        self.assertTrue(
            all(
                o["documented"]
                for o in result.impact["obligations"]
                if o["declaration"] == declaration
            )
        )

    def test_automatic_functor_selectors(self):
        """A callable class is an Operation: report selectors and typed calls."""
        target = "worker.Format.__call__"
        result = self.edit_scenario("python/automatic_functor_selectors", target)
        self.assertEqual(result.sites(target, expression="fn"), [])
        self.assertEqual(
            result.answers(target, expression="style", kind="call"), {"app.execute": "reaches"}
        )
        self.assertEqual(
            {s["owner"] for s in result.sites(target, path="app.py", kind="select")},
            {"app", "app.report", "app.retain", "app.choose"},
        )

    def test_functor_in_constructor(self):
        """A constructor parameter can bind a callback to a protocol in another module."""
        target = "app.Even.__call__"
        result = self.edit_scenario("python/functor_in_constructor", target)
        self.assertIn((target, "engine.Pred.__call__"), result.obligations())
        self.assertEqual(
            result.answers(target, expression="self.keep"), {"engine.Filter.choose": "covered"}
        )
        self.assertIn("app.report", result.answers(target, kind="select"))

    def test_functor_return_witness_changes(self):
        """Changing the concrete callback returned by a factory replaces its obligation."""
        plain, currency = "styles.Plain.__call__", "styles.Currency.__call__"
        result = self.edit_scenario("python/functor_return_witness_changes", plain, currency)
        for old, target in [(True, plain), (False, currency)]:
            self.assertEqual(
                result.answers(target, expression="style", old=old), {"app.render": "covered"}
            )
            compat = [
                o
                for o in result.diff["removed_obligations" if old else "added_obligations"]
                if o["check"] == "compatibility"
            ]
            (change,) = compat
            self.assertEqual(
                (change["implementation"], change["declaration"]), (target, "api.Label.__call__")
            )

    def test_functor_protocol_structural_match(self):
        """A callable class matching a named Protocol stays covered even without a hand-over."""
        files = {
            "app.py": """from typing import Any, Protocol
class Check(Protocol):
    def __call__(self, value: str) -> bool: ...
class Valid:
    def __call__(self, value: str) -> bool: return bool(value)
def filter_name(check: Check): return check("cpu")
def configured(validator: Any): return filter_name(validator)
""",
        }
        target = "app.Valid.__call__"
        result = self.edit(files, "app.py", "return filter_name(validator)", "return False", target)
        self.assertEqual(
            result.answers(target, old=True, expression="check"), {"app.filter_name": "covered"}
        )
        self.assertEqual(result.answers(target, expression="check"), {"app.filter_name": "covered"})
        for old in (True, False):
            self.assertIn((target, "app.Check.__call__"), result.obligations(old=old))

    def test_bound_method_as_callback(self):
        """Selecting a bound method on a base still relies on the base's promise."""
        target = "events.Audit.emit"
        result = self.edit_scenario("python/bound_method_as_callback", target)
        self.assertEqual(
            result.answers(target, expression="sink.emit"),
            {"app.subscribe": "covered", "app.log": "reaches", "app.count": "ruled_out"},
        )
        self.assertIn((target, "events.Sink.emit"), result.obligations())

    def test_async_scheduling(self):
        """The event loop receives a callback, while the task group receives a coroutine."""
        files = {
            "tasks.py": """def flush(batch): return len(batch)
async def store(batch): return flush(batch)
""",
            "app.py": """import asyncio
from tasks import flush, store
async def run(batch):
    loop = asyncio.get_running_loop()
    loop.call_soon(flush, batch)
    async with asyncio.TaskGroup() as group:
        group.create_task(store(batch))
""",
        }
        flush, store = "tasks.flush", "tasks.store"
        result = self.edit(files, "tasks.py", "len(batch)", "len(set(batch))", flush, store)
        self.assertEqual(result.answers(flush, kind="reference"), {"app.run": "reaches"})
        self.assert_calls(result, flush, [("tasks.store", "reaches")])
        self.assert_calls(result, store, [("app.run", "reaches")])

    def test_async_bound_completion_handler(self):
        """Changing the completion hook affects the task that installs it."""
        target = "callbacks.Reporter.done"
        result = self.edit_scenario("python/async_bound_completion_handler", target)
        self.assertCountEqual(
            [(s["expression"], s["answer"]) for s in result.sites(target, owner="app.batch")],
            [("output.done", "reaches"), ("metrics.done", "ruled_out")],
        )

    def test_async_functor_field(self):
        """An async callback field and a direct callback can share one implementation."""
        files = {
            "jobs.py": """class Decode:
    async def __call__(self, data: bytes) -> str: return data.decode()
class Pipeline:
    def __init__(self, decoder: Decode): self.decoder = decoder
    async def run(self, raw: bytes): return await self.decoder(raw)
""",
            "app.py": """from jobs import Decode, Pipeline
async def probe(sample: bytes, decoder: Decode): return await decoder(sample)
async def batch(raw: bytes): return await Pipeline(Decode()).run(raw)
""",
        }
        target = "jobs.Decode.__call__"
        result = self.edit(files, "jobs.py", "data.decode()", "data.hex()", target)
        self.assertEqual(
            result.answers(target, expression="self.decoder", kind="call"),
            {"jobs.Pipeline.run": "reaches"},
        )
        self.assertEqual(
            result.answers(target, expression="decoder", kind="call"), {"app.probe": "reaches"}
        )
        self.assertEqual(
            {s["owner"] for s in result.sites(target, kind="select")},
            {"jobs.Pipeline.__init__", "app.batch"},
        )

    def test_awaited_callback_factory(self):
        """Look up a callback in the async factory's module before invoking it."""
        target = "jobs.Decode.__call__"
        result = self.edit_scenario("python/awaited_callback_factory", target)
        self.assertEqual(
            result.answers(target, expression="convert", kind="call"),
            {"app.decode": "reaches"},
        )

    def test_async_generator_element(self):
        """An asynchronous iteration variable inherits the declared element type."""
        files = {
            "events.py": """from collections.abc import AsyncIterator
class Message:
    def ack(self): return True
async def receive() -> AsyncIterator[Message]: yield Message()
""",
            "app.py": """from events import receive
async def drain():
    async for message in receive(): message.ack()
async def checks():
    return [message.ack() async for message in receive()]
""",
        }
        target = "events.Message.ack"
        result = self.edit(files, "events.py", "True", "False", target)
        self.assert_calls(result, target, [("app.drain", "reaches"), ("app.checks", "reaches")])

    def test_overloaded_converters(self):
        """A change to one signature affects the group, including calls with unpacked arguments."""
        target = "parse.parse"
        result = self.edit_scenario("python/overloaded_converters", target, outline=["parse.py"])
        self.assertEqual(result.diff["candidates"], [target])
        (group,) = [u for u in result.outlines["parse.py"]["units"] if u["name"] == "parse"]
        self.assertEqual(len(group["overloads"]), 2)
        self.assertIn("str | bytes", group["overloads"][1]["signature"])
        self.assert_calls(
            result,
            target,
            [("app.whole", "reaches"), ("app.binary", "reaches"), ("app.invoke", "reaches")],
        )
        self.assertEqual(result.answers(target, kind="reference"), {"app.choose": "reaches"})

    def test_overloaded_bound_result(self):
        """An overload returning the selected type keeps a chained method in the review set."""
        target = "factory.Fast.run"
        result = self.edit_scenario("python/overloaded_bound_result", target)
        self.assert_calls(result, target, [("app.apply", "reaches")])

    def test_callback_uses_comprehension_variable(self):
        """Container element types also apply to lambda bodies inside a comprehension."""
        files = {
            "renderers.py": """class Chart:
    def render(self, row): return str(row)
class Table:
    def render(self, row): return repr(row)
""",
            "app.py": """from renderers import Chart, Table
def charts(items: list[Chart]): return [lambda row, c=c: c.render(row) for c in items]
def tables(items: list[Table]): return [lambda row: c.render(row) for c in items]
""",
        }
        target = "renderers.Chart.render"
        table = "renderers.Table.render"
        result = self.edit(files, "renderers.py", "str(row)", "repr(row)", target, table)
        # Default captures Chart (reaches), while a caller could still supply Table (unknown).
        (chart,) = result.sites(target, owner="app.charts", kind="call")
        self.assertEqual(chart["answer"], "reaches")
        self.assertEqual(
            result.answers(target, owner="app.tables", kind="call"), {"app.tables": "ruled_out"}
        )
        self.assertEqual(
            result.answers(table, kind="call"),
            {"app.charts": "unknown", "app.tables": "reaches"},
        )

    def test_decorated_class(self):
        """Applying a decorator to a class runs during the defining module's import."""
        files = {
            "registry.py": """PLUGINS = {}
def register(cls):
    PLUGINS[cls.__name__] = cls
    return cls
""",
            "plugin.py": """from registry import register
@register
class Plugin:
    def run(self): pass
""",
        }
        target = "registry.register"
        result = self.edit(files, "registry.py", "cls.__name__", "cls.__qualname__", target)
        (site,) = result.sites(target, kind="decorate")
        self.assertEqual(
            (site["owner"], site["on_definition"], site["answer"]),
            ("plugin", "plugin.Plugin", "reaches"),
        )

    def test_annotation_is_not_callback_selection(self):
        """Merely naming a callback class in an annotation creates no executable use."""
        files = {
            "callbacks.py": """class Formatter:
    def __call__(self, value): return str(value)
""",
            "app.py": """from callbacks import Formatter
def identity(fn: Formatter) -> Formatter:
    old: Formatter = fn
    return old
def default(): return Formatter()
""",
        }
        target = "callbacks.Formatter"
        result = self.edit(
            files, "callbacks.py", "class Formatter:", "class Formatter:\n    version = 2", target
        )
        self.assertEqual(result.answers(target), {"app.default": "reaches"})

    def test_overridden_accessors(self):
        """An overriding setter inherits the base setter's promise."""
        getter, setter = "model.Gauge.value", "model.Gauge.value#2"
        result = self.edit_scenario("python/overridden_accessors", getter, setter)
        self.assertEqual(
            result.obligations(),
            {(getter, "model.Meter.value"), (setter, "model.Meter.value#2")},
        )
        self.assertEqual(result.answers(getter, path="app.py"), {"app.poll": "covered"})
        self.assertEqual(
            result.answers(setter, path="app.py"),
            {"app.zero": "covered", "app.calibrate": "reaches"},
        )

    def test_inherited_callback_in_sibling(self):
        """Two siblings share a base, but only one overrides the callback."""
        files = {
            "events.py": """class Sink:
    def emit(self, event): pass
class Audit(Sink):
    def emit(self, event): print(event)
class Silent(Sink): pass
""",
            "app.py": """from events import Sink, Silent
def subscribe(bus, sink: Sink): bus.add(sink.emit)
def discard(bus, sink: Silent): bus.add(sink.emit)
""",
        }
        target = "events.Audit.emit"
        result = self.edit(files, "events.py", "print(event)", "print(repr(event))", target)
        self.assertEqual(
            result.answers(target, expression="sink.emit"),
            {"app.subscribe": "covered", "app.discard": "ruled_out"},
        )

    def test_comprehension_scope(self):
        """A comprehension's iteration variable cannot overwrite a parameter."""
        files = {
            "models.py": """class Product:
    def save(self): return 1
class Draft:
    def save(self): return 0
""",
            "app.py": """from models import Product, Draft
def collect(row: Draft, rows: list[Product]):
    written = [row.save() for row in rows]
    return written, row.save()
""",
        }
        target = "models.Product.save"
        result = self.edit(files, "models.py", "return 1", "return 2", target)
        self.assertCountEqual(
            [(s["line"], s["answer"]) for s in result.sites(target, expression="row.save")],
            [(3, "reaches"), (4, "ruled_out")],
        )

    def test_overload_accepting_a_functor(self):
        """A hand-over to a callback parameter can appear only in an overload signature."""
        target = "app.Positive.__call__"
        result = self.edit_scenario("python/overload_accepting_a_functor", target)
        self.assertIn((target, "engine.Check.__call__"), result.obligations())
        self.assertIn("app.keep", result.answers(target, kind="select"))

    def test_different_keyword_does_not_supply_a_callback(self):
        """Passing a class to an unrelated keyword leaves the obligation potential until bound."""
        files = {
            "engine.py": """from typing import Protocol
class Render(Protocol):
    def label(self) -> str: ...
def configure(*, render: Render | None = None, debug: object = None):
    if render is not None: return render.label()
""",
            "app.py": """from engine import configure
class Plain:
    def label(self) -> str: return "item"
def initialize(): return configure(debug=Plain())
""",
        }
        target = "app.Plain.label"
        result = self.edit(files, "app.py", "debug=Plain()", "render=Plain()", target)
        for old, expected_check in [(True, "potential"), (False, "compatibility")]:
            (ob,) = [
                o
                for o in result.bindings[old]["obligations"]
                if (o["implementation"], o["declaration"]) == (target, "engine.Render.label")
            ]
            self.assertEqual(ob["check"], expected_check)
            self.assertEqual(
                result.answers(target, old=old, expression="render.label"),
                {"engine.configure": "covered"},
            )

    def test_three_level_nonlocal_and_order(self):
        """Three-level nonlocal resolves to the declaring outer function even when written after."""
        circle, square = "shapes.Circle.draw", "shapes.Square.draw"
        result = self.edit_scenario("python/three_level_nonlocal_and_order", circle, square)
        self.assertEqual(
            result.answers(circle, kind="call"),
            {
                "app.outer_late": "reaches",
                "app.outer_passthrough": "reaches",
                "app.outer_walrus": "reaches",
            },
        )
        self.assertEqual(
            result.answers(square, kind="call"),
            {
                "app.outer_late": "reaches",
                "app.outer_passthrough": "reaches",
                "app.outer_walrus": "reaches",
            },
        )

    def test_property_decorators_and_custom_setter_suffix(self):
        """Cached properties and functional setters act as accessors; custom .setter does not."""
        result = self.edit_scenario(
            "python/property_decorators_and_custom_setter_suffix",
            "shapes.Circle.draw",
            "app.FunctionalBox.item",
            "app.SubProp.item",
            "app.App.handle",
            "app.App.setter",
        )
        self.assertEqual(
            result.answers("shapes.Circle.draw", kind="call"),
            {"app.read_cached": "reaches"},
        )
        self.assertEqual(
            len(result.sites("shapes.Circle.draw", owner="app.read_cached", kind="call")),
            4,
        )
        self.assertEqual(
            result.answers("app.FunctionalBox.item", kind="write"),
            {"app.write_func": "reaches", "app.write_sub": "ruled_out"},
        )
        self.assertEqual(
            result.answers("app.SubProp.item", kind="write"),
            {"app.write_func": "ruled_out", "app.write_sub": "reaches"},
        )
        self.assertEqual(
            result.answers("app.App.handle", kind="call"),
            {"app.run_app": "reaches"},
        )
        self.assertEqual(
            result.answers("app.App.setter", kind="call"),
            {"app.run_app": "reaches"},
        )
        item_obligations = {
            (o["implementation"], o["declaration"])
            for o in result.bindings[False]["obligations"]
            if o["declaration"] == "app.HasItem.item"
        }
        self.assertEqual(
            item_obligations,
            {
                ("app.CachedDirect.item", "app.HasItem.item"),
                ("app.CachedAlias.item", "app.HasItem.item"),
                ("app.AliasedProp.item", "app.HasItem.item"),
                ("app.BuiltinProp.item", "app.HasItem.item"),
                ("base.BaseProp.item", "app.HasItem.item"),
            },
        )

    def test_dynamic_lookup_patch_object_and_operator_helpers(self):
        """Aliased/kwarg patch.object and operator methodcaller/attrgetter record lookups."""
        files = load_scenario("python/dynamic_lookup_patch_object_and_operator_helpers/before")
        result = self.edit_scenario(
            "python/dynamic_lookup_patch_object_and_operator_helpers", "shapes.Circle.draw"
        )
        lookups = result.sites("shapes.Circle.draw", owner="app.static_lookups", kind="lookup")
        self.assertEqual(len(lookups), 5)
        self.assertTrue(all(s["answer"] == "unknown" for s in lookups))
        dyn_lints = [d for d in result.lint["diagnostics"] if d["kind"] == "dynamic_lookup"]
        self.assertEqual(len(dyn_lints), 4)
        static_start = files["app.py"].index("def static_lookups")
        dyn_start = files["app.py"].index("def dynamic_lookups")
        self.assertTrue(all(d["start"] >= dyn_start for d in dyn_lints))
        self.assertTrue(all(d["start"] > static_start for d in dyn_lints))

    def test_pytest_setattr_by_path(self):
        """The value in ``monkeypatch.setattr("shop.Order.send", value)`` is no attribute's name.

        The path is still a use. The form with an object, a computed path, and the built-in
        ``setattr`` on a string keep their lookups and warnings.
        """
        files = load_scenario("python/pytest_setattr_by_path/before")
        send, fake = "shop.Order.send", "shop.Order.fake"
        result = self.edit_scenario("python/pytest_setattr_by_path", send, fake)
        self.assertCountEqual(
            [(s["owner"], s["kind"], s["answer"]) for s in result.sites(send)],
            [("test_shop.by_path", "name_in_text", "reaches")] * 3
            + [("test_shop.by_name", "lookup", "unknown")] * 2
            + [("test_shop.computed", "name_in_text", "reaches")],
        )
        self.assertEqual(result.sites(fake), [])
        starts = [d["start"] for d in result.lint["diagnostics"] if d["kind"] == "dynamic_lookup"]
        source = files["test_shop.py"]
        self.assertEqual(len(starts), 3)
        self.assertGreater(min(starts), source.index("def computed"))

    def test_python_soundness_and_edge_regressions(self):
        """Cover match-or, mocker.patch.object, cross-file compat, setters, receivers, walrus."""
        result = self.edit_scenario(
            "python/python_soundness_and_edge_regressions", "shapes.Square.draw"
        )
        # `(Circle() | DEFAULT_SHAPE) as c` must NOT falsely rule out Square.draw!
        match_hits = result.sites("shapes.Square.draw", owner="app.match_or_soundness")
        self.assertEqual([s["answer"] for s in match_hits], ["unknown"])

        circle = self.compare_scenario(
            "python/python_soundness_and_edge_regressions_2",
            ["shapes.Circle.draw"],
            outline=["app.py"],
        )
        # `mocker.patch.object(Circle, "draw")` emits a lookup site.
        self.assertTrue(
            circle.sites("shapes.Circle.draw", owner="app.pytest_mocker", kind="lookup")
        )
        # Cross-file `compat.cast` (positional and keyword `typ=`) reaches Circle.draw.
        cast_hits = circle.sites("shapes.Circle.draw", owner="app.cross_file_cast")
        self.assertEqual([s["answer"] for s in cast_hits], ["reaches", "reaches"])
        # Late-in-file `import typing as t` resolves `t.cast(Circle, x)`.
        self.assertEqual(
            [s["answer"] for s in circle.sites("shapes.Circle.draw", owner="app.late_typing_cast")],
            ["reaches"],
        )
        # `(z := Circle()).draw()` reaches Circle.draw without Square pollution.
        self.assertEqual(
            [
                s["answer"]
                for s in circle.sites("shapes.Circle.draw", owner="app.empty_star_and_walrus")
            ],
            ["reaches"],
        )
        self.assertEqual(
            [
                s["answer"]
                for s in result.sites("shapes.Square.draw", owner="app.empty_star_and_walrus")
            ],
            ["ruled_out"],
        )
        # Cross-file `@cached_property`, `self: "Child"`, and `cls: type["Child"]` resolve.
        self.assertEqual(
            [s["answer"] for s in circle.sites("shapes.Circle.draw", owner="app.use_child")],
            ["reaches", "reaches", "reaches"],
        )
        # `@MidBase.item.setter` is a setter (`set`), `@api.handler.setter` stays `method`.
        outline = {(u["name"], u["kind"]) for u in circle.outlines["app.py"]["units"]}
        self.assertIn(("Child.item", "set"), outline)
        self.assertIn(("Child.cached", "get"), outline)
        self.assertIn(("Child.not_a_setter", "method"), outline)

    def test_augassign_soundness_and_annotated_collections(self):
        """Unannotated `+=` keeps unknown bindings while annotated collections stay typed."""
        files = {
            "shapes.py": """class Circle:
    def draw(self) -> None:
        pass

class Square:
    def draw(self) -> None:
        return
""",
            "app.py": """from shapes import Circle, Square

def unannotated_aug(other):
    x = Circle()
    x += other
    x.draw()

def annotated_list_aug(more: list[Circle]):
    items: list[Circle] = []
    items += more
    for item in items:
        item.draw()
""",
        }
        result = self.edit(
            files,
            "shapes.py",
            "class Square:\n    def draw(self) -> None:\n        return",
            "class Square:\n    def draw(self) -> None:\n        return None",
            "shapes.Square.draw",
        )
        # Unannotated `x = Circle(); x += other` must NOT falsely rule out Square.draw.
        self.assertEqual(
            [s["answer"] for s in result.sites("shapes.Square.draw", owner="app.unannotated_aug")],
            ["unknown"],
        )
        # Annotated `items: list[Circle] = []; items += more` still rules out Square.draw.
        self.assertEqual(
            [
                s["answer"]
                for s in result.sites("shapes.Square.draw", owner="app.annotated_list_aug")
            ],
            ["ruled_out"],
        )

    def test_class_field_annotations_reach_nested_model_classes(self):
        """Class-body field annotations reference nested schema classes, not function params."""
        files = {
            "models.py": """class Inner:
    value: int
""",
            "app.py": """from typing import Annotated
from models import Inner

class Outer:
    item: Inner
    items: list[Inner] | None = None
    tagged: Annotated[Inner, "meta"]
    forward: "Inner"

def fn_only(x: Inner) -> Inner:
    local: Inner = x
    return local
""",
        }
        result = self.edit(files, "models.py", "    value: int", "    value: str", "models.Inner")
        sites = result.sites("models.Inner", answer="reaches")
        self.assertEqual(len(sites), 4)
        self.assertTrue(all(s.get("on_definition") == "app.Outer" for s in sites))
        self.assertEqual(result.sites("models.Inner", owner="app.fn_only"), [])

    def test_starred_tuple_comprehension_does_not_inherit_enclosing_return_type(self):
        """A starred tuple literal `(*A, *B)` infers element types, not the outer return type."""
        files = {
            "commands.py": """class Command:
    @property
    def name(self) -> str:
        return "cmd"

COMMANDS: tuple[Command, ...] = ()
EXTRA: tuple[Command, ...] = ()

def completions(prefix: str) -> list[str]:
    return [c.name for c in (*COMMANDS, *EXTRA) if c.name.startswith(prefix)]
""",
        }
        result = self.edit(
            files,
            "commands.py",
            '        return "cmd"',
            '        return "slash"',
            "commands.Command.name",
        )
        sites = result.sites("commands.Command.name", owner="commands.completions")
        self.assertEqual(len(sites), 2)
        self.assertEqual([s["answer"] for s in sites], ["reaches", "reaches"])

    def test_conditional_definitions_keep_their_own_type_parameter_bounds(self):
        """Two definitions of one name with different bounds do not overwrite each other's bound."""
        r = self.edit_scenario(
            "python/conditional_type_parameters", "shapes.Circle.draw", "shapes.Square.draw"
        )
        for old in (True, False):
            for target, reached, other in (
                ("shapes.Circle.draw", "", "#2"),
                ("shapes.Square.draw", "#2", ""),
            ):
                # The edit swaps the two bounds of `redirected`.
                swapped = (reached, other) if old else (other, reached)
                self.assert_calls(
                    r,
                    target,
                    [
                        (f"app.show{reached}", "reaches"),
                        (f"app.show{other}", "ruled_out"),
                        (f"app.Frame{reached}.show", "reaches"),
                        (f"app.Frame{other}.show", "ruled_out"),
                        (f"app.redirected{swapped[0]}", "reaches"),
                        (f"app.redirected{swapped[1]}", "ruled_out"),
                    ],
                    old=old,
                )

    def test_augmented_assignment_taints_a_literal_start_value(self):
        """`total = 0; total += Money()` may be a Money, while an annotated total stays typed."""
        r = self.edit_scenario("python/augmented_literal_start", "money.Money.fmt")
        self.assert_calls(
            r,
            "money.Money.fmt",
            [
                ("app.number", "unknown"),
                ("app.text", "unknown"),
                ("app.Ledger.show", "unknown"),
                ("app.annotated", "ruled_out"),
                ("app.parameter", "ruled_out"),
                ("app.not_augmented", "ruled_out"),
            ],
        )

    def test_external_attribute_cast_and_annotation_keep_the_class_type_possible(self):
        """A claimed type in a conditional `b.item = ...` does not replace the class's own type."""
        r = self.edit_scenario("python/external_attribute_claims", "shapes.Square.draw")
        self.assert_calls(
            r,
            "shapes.Square.draw",
            [
                ("app.cast_write", "unknown"),
                ("app.aliased_cast_write", "unknown"),
                ("app.annotated_write", "unknown"),
                ("app.annotated_call_write", "unknown"),
                ("app.Own.show", "ruled_out"),
                ("app.Own.show", "ruled_out"),
                ("app.local_cast", "ruled_out"),
            ],
        )

    def test_quoted_field_annotations_reach_nested_model_classes(self):
        """Quoted generics, unions and dotted names are read. Strings that are values are not."""
        r = self.edit_scenario(
            "python/quoted_field_annotations",
            "models.Inner",
            gaps={"joined.py": "escaped or concatenated Python annotation at line 5"},
        )
        sites = [s for s in r.sites("models.Inner") if s["kind"] != "import"]
        self.assertCountEqual(
            [(s.get("on_definition"), s["answer"]) for s in sites if s["kind"] == "reference"],
            [
                (f"app.{name}", "reaches")
                for name in (
                    "Bare",
                    "Generic",
                    "Optional",
                    "Dotted",
                    "Aliased",
                    "Nested",
                    "Multiline",
                    "Padded",
                )
            ],
        )
        source = (self.root / "app.py").read_text()
        self.assertEqual(
            {source[s["start"] : s["end"]] for s in sites if s["kind"] == "reference"},
            {"Inner", "models.Inner", "Renamed"},
        )

    def test_accessors_added_to_an_inherited_property(self):
        """`@x.setter` and `@x.deleter` extend a property that began as `@Base.x.<accessor>`."""
        r = self.compare_scenario(
            "python/accessors_added_to_an_inherited_property",
            ["base.A.x", "app.B.x#2", "app.C.x", "app.C.x#2", "app.C.x#3"],
            outline=["app.py"],
        )
        self.assertEqual(
            {
                u["name"]: u["kind"]
                for u in r.outlines["app.py"]["units"]
                if u["name"][:2] in {"B.", "C.", "D.", "E."}
            },
            {
                "B.x": "set",
                "B.x#2": "delete",
                "C.x": "get",
                "C.x#2": "set",
                "C.x#3": "delete",
                "D.x": "get",
                "E.y": "method",
            },
        )
        self.assertEqual(r.answers("app.C.x#2", answer="reaches"), {"app.write": "reaches"})
        self.assertEqual(r.answers("app.B.x#2", answer="reaches"), {"app.remove": "reaches"})
        self.assertEqual(r.answers("app.C.x", answer="reaches"), {"app.read": "reaches"})
        self.assertEqual(r.obligations(), {("app.C.x", "base.A.x"), ("app.D.x", "base.A.x")})
