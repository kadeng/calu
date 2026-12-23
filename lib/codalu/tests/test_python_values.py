"""Check how Python value types affect caller selection.

The scenarios compare the same temporary project under four indexing modes.
The worker parses the source without executing any example.
"""

from scenario import Scenario, load_scenario


class Values(Scenario):
    """Guard against exclusions that are only true of one possible value."""

    def test_parameterized_constructors(self):
        """Follow a class subscription through an import, a call, and the result's method."""
        queue, box = "model.Queue.__init__", "model.Box.__init__"
        listener, contract = "model.Listener.note", "model.Receiver.note"
        r = self.compare_scenario(
            "python/parameterized_constructors",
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
        target = "app.Logger.__call__"
        r = self.compare_scenario("python/value_call_candidates", [target])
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
        r = self.compare_scenario(
            "python/operation_decorators_metaclasses_and_globals",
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
        pair, special = "app.Pair.__init__", "app.Special.__init__"
        r = self.compare_scenario("python/constructor_arity", [pair, special])
        for old, factories in [(True, 2), (False, 3)]:
            self.assertCountEqual(
                [s["expression"] for s in r.sites(pair, old=old, kind="construct")],
                ["cls", "Alias"] + ["make"] * factories,
            )
            self.assertEqual(len(r.sites(special, old=old, expression="make")), 4)

    def test_construction_through_values(self):
        """Calling an ordinary instance differs from invoking a factory or a class value."""
        target = "app.Log.__init__"
        r = self.compare_scenario("python/construction_through_values", [target])
        self.assertEqual(
            {s["expression"] for s in r.sites(target, kind="construct")}, {"make", "other", "cls"}
        )

    def test_callable_return_rules_out_construction(self):
        """A value declared to return None or a built-in cannot be an ordinary class."""
        log, text, odd = "app.Log.__init__", "app.Text.__init__", "app.Odd.__init__"
        r = self.compare_scenario("python/callable_return_rules_out_construction", [log, text, odd])
        through_value = {
            "make": "unknown",  # declared to return a Log: it may be the class itself
            "base": "unknown",  # declared to return an object
            "anything": "unknown",  # declared to return Any
            "bare": "unknown",  # a Callable without arguments
            "later": "unknown",  # an awaitable: a class may define __await__
            "other": "unknown",  # no annotation
        }
        ruled_out = {
            "done": "callable returns None",
            "flag": "callable returns bool",
            "maybe": "callable returns None or str",
            "aliased": "callable returns None",  # Callable under another name
            "hook": "callable returns None",  # through a type alias of another file
        }
        for old in (True, False):
            in_run = [s for s in r.sites(log, old=old, kind="construct") if s["owner"] == "app.run"]
            self.assertEqual(
                {s["expression"]: s["answer"] for s in in_run},
                {**through_value, **dict.fromkeys(ruled_out, "ruled_out")},
            )
            self.assertEqual(
                {s["expression"]: s["reason"] for s in in_run if s["answer"] == "ruled_out"},
                ruled_out,
            )
            # A later assignment of the class wins over the parameter's annotation.
            self.assertEqual(
                r.answers(log, expression="done", old=old),
                {"app.run": "ruled_out", "app.rebound": "reaches"},
            )
            # A class with a built-in base, or with a metaclass, is never ruled out this
            # way: its instance may be a str, and its metaclass decides what a call gives.
            for target in (text, odd):
                self.assertEqual(
                    {s["answer"] for s in r.sites(target, old=old, kind="construct")},
                    {"unknown"},
                )
                self.assertEqual(
                    len(r.sites(target, old=old, kind="construct", owner="app.run")), 11
                )

    def test_callable_return_class_rules_out_other_classes(self):
        """A value declared to return a class can only be that class or one below it.

        The scenario `python/callable_return_class` calls thirteen parameters of `run`,
        each declared as a `Callable` with another return type. The two states differ in
        one line: `Both(Plain)` becomes `Both(Plain, Shape)`.
        """
        lone, plain, shape = (f"shapes.{name}.__init__" for name in ("Lone", "Plain", "Shape"))
        refused, decode = "errors.Refused.__init__", "errors.Decode.__init__"
        r = self.compare_scenario(
            "python/callable_return_class", [lone, plain, shape, refused, decode]
        )
        returns = {
            "none": "None",
            "shape": "shapes.Shape",
            "plain": "shapes.Plain",  # imported as `Call` from collections.abc
            "lone": "shapes.Lone",
            "refused": "errors.Refused",  # named through its module
            "either": "shapes.Lone or shapes.Shape",
            "maybe": "None or shapes.Lone",
            "listed": "list[shapes.Shape]",
            "aliased": "shapes.Shape",  # through a type alias of another file
        }
        # No return type of these proves anything: a protocol admits any class by its
        # shape, a class below `abc.ABC` can register others, `type[Lone]` is no
        # instance, and a type variable can be any class.
        open_ended = {"named", "abstract", "typed", "generic"}

        def ruled_out(target, old):
            """Check the sites of `run` for one constructor and name the ruled-out ones.

            Args:
                target: The constructor.
                old: True for the state before the edit.

            Returns:
                The expressions of `run` that cannot construct the target's classes.
                Fails the test unless `run` has all thirteen sites, each one is
                `ruled_out` or `unknown`, and each ruled-out one gives its declared
                return type as the reason.
            """
            sites = r.sites(target, old=old, kind="construct", owner="app.run")
            answers = {s["expression"]: s["answer"] for s in sites}
            self.assertEqual(set(answers), set(returns) | open_ended)
            self.assertLessEqual(set(answers.values()), {"ruled_out", "unknown"})
            out = {e for e, answer in answers.items() if answer == "ruled_out"}
            self.assertEqual(
                {s["expression"]: s["reason"] for s in sites if s["answer"] == "ruled_out"},
                {e: f"callable returns {returns[e]}" for e in out},
            )
            return out

        for old in (True, False):
            # `Lone` has no class below it: every value that returns another class, None
            # or a list is ruled out; `either` and `maybe` may return a Lone.
            self.assertEqual(
                ruled_out(lone, old), {"none", "shape", "plain", "refused", "listed", "aliased"}
            )
            # `Shape.__init__` runs for Shape and Circle. `Both()` runs `Plain.__init__`.
            self.assertEqual(
                ruled_out(shape, old), {"none", "plain", "lone", "refused", "maybe", "listed"}
            )
            # A class below `Exception` is an ordinary instance type: it is neither None
            # nor a list, and no Shape, Plain or Lone.
            self.assertEqual(
                ruled_out(refused, old),
                {"none", "shape", "plain", "lone", "either", "maybe", "listed", "aliased"},
            )
            # `json.JSONDecodeError` is a base Codalu hasn't read: nothing is ruled out.
            self.assertEqual(ruled_out(decode, old), set())
        # `Plain.__init__` runs for Plain and Both. Before the edit neither is a Shape.
        self.assertEqual(
            ruled_out(plain, True),
            {"none", "shape", "lone", "refused", "either", "maybe", "listed", "aliased"},
        )
        # After it `Both` is a Shape too, so a value that returns a Shape may be `Both`.
        self.assertEqual(ruled_out(plain, False), {"none", "lone", "refused", "maybe", "listed"})

    def test_callable_return_class_keeps_a_class_it_cannot_be_sure_of(self):
        """A class whose instances or ancestors are uncertain is never ruled out.

        The scenario `python/callable_return_unsure_class` calls three parameters of
        `run`, declared to return a `Shape`, an `AppError` and a `str`. The two states
        differ in one line of `retries.py`: `from errors import AppError` becomes
        `from errors import *`. `errors` has a class `TimeoutError` of its own, so after
        the edit the base of `RetryTimeout` and of `Both` is that class and not Python's.
        """
        made = ["shapes.Made.__new__", "shapes.Made.__init__"]
        chosen, assigned = "shapes.Chosen.__init__", "shapes.Assigned.__init__"
        late, retry = "shapes.Late.__init__", "retries.RetryTimeout.__init__"
        app_error = "errors.AppError.__init__"
        r = self.compare_scenario(
            "python/callable_return_unsure_class",
            [*made, chosen, assigned, late, retry, app_error],
            gaps={"retries.py": "unresolved wildcard import"},
        )
        all_unknown = {"shape": "unknown", "failed": "unknown", "text": "unknown"}
        all_ruled_out = {"shape": "ruled_out", "failed": "ruled_out", "text": "ruled_out"}

        def answers(target, old):
            """Give the answer of each of the three calls in `run` for one constructor.

            Args:
                target: The constructor.
                old: True for the state before the edit.

            Returns:
                Called parameter -> answer.
            """
            sites = r.sites(target, old=old, kind="construct", owner="app.run")
            return {s["expression"]: s["answer"] for s in sites}

        for old in (True, False):
            # `Made.__new__` returns a Shape, so `Made` fits a value declared to return
            # one, and its `__init__` goes with it. `Assigned` gets its `__new__` by an
            # assignment in its body.
            for target in (*made, assigned):
                self.assertEqual(answers(target, old), all_unknown, target)
            # `Base` is defined in both branches of an `if`, once below `Shape`. Which
            # one `Chosen` inherits from is decided when the program runs.
            self.assertEqual(answers(chosen, old), all_unknown)
        # Before the edit no file has a wildcard import. `Late` and `RetryTimeout` are
        # below Python's own `TimeoutError`: neither a Shape nor an AppError nor a str.
        self.assertEqual(answers(late, True), all_ruled_out)
        self.assertEqual(answers(retry, True), all_ruled_out)
        # `AppError.__init__` runs for `AppError` and `errors.TimeoutError`. A value that
        # returns an AppError may be either; none of them is a Shape or a str.
        self.assertEqual(
            answers(app_error, True),
            {"shape": "ruled_out", "failed": "unknown", "text": "ruled_out"},
        )
        # After it `TimeoutError` in `retries.py` is `errors.TimeoutError`, which Codalu
        # does not resolve through the wildcard. `RetryTimeout` is an AppError, and
        # `Both` is a Shape that runs `AppError.__init__`. A wildcard import can hide
        # such a class in any file, so nothing is ruled out by this rule: not for `Late`
        # either, whose own file didn't change.
        for target in (late, retry, app_error):
            self.assertEqual(answers(target, False), all_unknown, target)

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
        target = "app.Writer.send"
        r = self.compare_scenario("python/recursive_assignment", [target])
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
        target = "entry.Record.__post_init__"
        result = self.compare_scenario(
            "python/dataclass_post_init", [target], inspect=["app.direct"]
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
        target, local = "app.Item.__post_init__", "app.Local.__post_init__"
        result = self.compare_scenario(
            "python/dataclass_decorator_lookup", [target, local], inspect=["app.make"]
        )
        self.assertEqual(result.sites(local, kind="implicit"), [])
        self.assertEqual(result.answers(target, old=True, kind="implicit"), {"app.make": "unknown"})
        self.assertEqual(result.answers(target, kind="implicit"), {"app.make": "reaches"})
        (call,) = result.callees["app.make"]["callees"]
        self.assertEqual({d["id"] for d in call["definitions"]}, {"app.Item", target})

    def test_callback_table(self):
        """Keep registrations and indirect uses separate when an entry changes target."""
        local, remote, backup = "storage.local", "storage.remote", "storage.backup"
        result = self.compare_scenario(
            "python/callback_table", [local, remote, backup], inspect=["app.by_name"]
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
        target = "app.Writer.send"
        result = self.compare_scenario("python/contextmanager_results", [target])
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
        target = "app.B.show"
        result = self.compare_scenario("python/tuple_iteration", [target])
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
        target = "app.B.show"
        result = self.compare_scenario("python/async_iteration", [target])
        self.assert_calls(result, target, [("app.plain", "ruled_out"), ("app.task", "reaches")])

    def test_free_function_and_receiver(self):
        """A concrete instance can't be the homonymous function, but a callback might be."""
        target = "job.run"
        result = self.compare_scenario("python/free_function_and_receiver", [target])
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
        point_init = "app.Point.__init__"
        queue_init = "types_mod.ChangeQueue.__init__"
        mailer_send = "types_mod.Mailer.send"
        result = self.compare_scenario(
            "python/class_as_value_and_generic_alias_constructors",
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
        result = self.compare_scenario(
            "python/forwarding_and_decoration",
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
        source = load_scenario("python/aliased_and_inline_cast_claims/before")["app.py"]
        target = "app.Circle.draw"
        r = self.compare_scenario("python/aliased_and_inline_cast_claims", [target])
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
        claim_starts = {d["start"] for d in r.lint["diagnostics"] if d["kind"] == "type_claim"}
        self.assertEqual(len(claim_starts), 6)
        self.assertNotIn(source.rindex("Square, x)\n    y.draw()\n"), claim_starts)

    def test_attribute_writes_nesting_classmethod_and_conditional(self):
        """Nested self., classmethod cls., multiline writes merge; conditional b.item taints."""
        circle, square = "app.Circle.draw", "app.Square.draw"
        r = self.compare_scenario(
            "python/attribute_writes_nesting_classmethod_and_conditional", [circle, square]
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
        target = "app.Op.__call__"
        r = self.compare_scenario("python/pep613_and_pep604_union_type_aliases", [target])
        self.assertEqual(
            r.answers(target, kind="call"),
            {"app.use1": "reaches", "app.use2": "reaches"},
        )
        self.assertEqual([d for d in r.lint["diagnostics"] if d["kind"] == "type_claim"], [])

    def test_field_named_like_a_method(self):
        """A field with a plain value isn't the method of its name. A callable one may be."""
        target = "app.rows.Row.line"
        r = self.compare_scenario("python/field_named_like_a_method", [target])
        plain = [
            *("app.places.Counter.__init__",) * 2,
            "app.users.a_number",
            "app.users.a_number_under_another_name",
            "app.users.an_optional_text",
            *("app.users.an_object",) * 2,
            *("app.users.an_assigned_number",) * 2,
            "app.users.an_inherited_number",
            "app.users.places_of_a_tuple",
            "app.users.places_of_a_list",
            "app.users.places_of_both",
            "app.users.places_of_a_parameter",
            *("app.users.the_first_place",) * 3,
        ]
        open_ones = [
            "app.places.Empty.__init__",
            "app.places.Replaced.__init__",
            "app.places.Replaced.replace",
            "app.places.ReplacedAbove.replace",
            "app.places.ReplacedAbove.reset",
            "app.users.a_function",
            "app.users.a_function_under_another_name",
            "app.users.a_number_under_an_assigned_name",
            "app.users.a_number_or_a_function",
            "app.users.a_protocol",
            "app.users.anything",
            "app.users.a_type_variable",
            "app.users.a_library_type",
            "app.users.a_class_with_an_unknown_base",
            "app.users.an_empty_field",
            "app.users.a_replaced_number",
            "app.users.a_replaced_number_in_the_other_order",
            "app.users.a_dynamic_class",
            "app.users.an_untyped_object",
        ]
        for old, switched in ((True, "ruled_out"), (False, "unknown")):
            self.assert_calls(
                r,
                target,
                [
                    ("app.users.the_method", "reaches"),
                    ("app.users.the_method_as_a_value", "reaches"),
                    *((owner, "ruled_out") for owner in plain),
                    *((owner, "unknown") for owner in open_ones),
                    ("app.users.a_switched_field", switched),
                ],
                old=old,
                kinds=("call", "read", "write"),
            )

    def test_dataclass_field_aliases(self):
        """Aliased dataclasses.field honors init=False, kw_only=True, and default_factory."""
        target = "app.Circle.draw"
        r = self.compare_scenario("python/dataclass_field_aliases", [target])
        (ob,) = [
            o
            for o in r.bindings[False]["obligations"]
            if (o["implementation"], o["declaration"]) == (target, "app.Sink.draw")
        ]
        self.assertEqual(ob["check"], "compatibility")
        self.assertEqual(len(ob["witnesses"]), 2)

    def test_lookup_cut_short_does_not_hide_later_calls(self):
        """A call whose type lookup is cut short leaves the shorter lookups after it intact."""
        for binding, last_name in (
            ("items: list[Shape] = make()\na23 = items[0]", "a23()"),
            ("items: list[Shape] = make()\na23 = [items[0]]", "a23[0]()"),
        ):
            with self.subTest(binding=binding):
                chain = "".join(f"a{i} = a{i + 1}\n" for i in range(22, -1, -1))
                source = (
                    "class Shape:\n    def __call__(self) -> int: return 1\n"
                    f"def f():\n    a0()\n    {last_name}\n{binding}\n{chain}"
                )
                target = "m.Shape.__call__"
                found = []
                for text in (source, source.replace("a0()", "pass")):
                    r = self.compare(
                        {"m.py": text}, {"m.py": text.replace("return 1", "return 2")}, [target]
                    )
                    # The call a0() itself has no site: calling a value of unknown type
                    # is no candidate for __call__.
                    self.assert_calls(r, target, [("m.f", "reaches")])
                    found.append(
                        [(s["line"], s["expression"], s["answer"]) for s in r.sites(target)]
                    )
                self.assertIn((5, last_name.removesuffix("()"), "reaches"), found[0])
                self.assertEqual(found[0], found[1])

    def test_project_type_named_like_a_typing_wrapper(self):
        """A project class Annotated[T] is a class of its own; typing.Annotated is its argument."""
        r = self.compare_scenario(
            "python/project_types_named_like_wrappers", ["lib.Annotated.get", "lib.Foo.get"]
        )
        project = {"use.project", "use.aliased"}
        library = {"use.library", "use.optional"}
        for target, reached, others in (
            ("lib.Annotated.get", project, library),
            ("lib.Foo.get", library, project),
        ):
            self.assert_calls(
                r,
                target,
                [(o, "reaches") for o in reached] + [(o, "ruled_out") for o in others],
            )

    def test_tuple_literal_positions(self):
        """An index selects one item of a tuple literal only where the positions are certain.

        Codalu splits the text of the literal without a parser. Where a comparison, a lambda,
        a comment or a nested quote could shift the positions, every item is a candidate.
        """
        r = self.compare_scenario(
            "python/tuple_literal_positions",
            ["shapes.First.go", "shapes.Second.go", "shapes.Third.go"],
        )
        uncertain = dict.fromkeys(
            [
                "use.compared",
                "use.compared_both_ways",
                "use.unpacked",
                "use.Holder.stored",
                "use.function",
                "use.commented",
                "use.formatted",
                "use.literal",
            ],
            "unknown",
        )
        reached = dict.fromkeys(uncertain, "reaches")
        expected = {
            # The wrong split joins First() with the comparison or the comment before it, so
            # its type is unknown there. In the generator, codalu takes the loop variable b
            # for the parameter b.
            "First": reached
            | {
                "use.plain": "ruled_out",
                "use.nested": "ruled_out",
                "use.compared_both_ways": "unknown",
                "use.commented": "unknown",
                "use.generated": "reaches",
            },
            "Second": reached
            | {"use.plain": "reaches", "use.nested": "reaches", "use.generated": "unknown"},
            "Third": uncertain
            | {
                "use.plain": "ruled_out",
                "use.nested": "ruled_out",
                "use.commented": "reaches",
                "use.generated": "unknown",
            },
        }
        for name, answers in expected.items():
            with self.subTest(name=name):
                self.assert_calls(r, f"shapes.{name}.go", list(answers.items()))
