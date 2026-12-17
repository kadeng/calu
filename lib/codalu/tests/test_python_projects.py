"""Two-version Python projects with hand-checked review sets.

Each scenario writes synthetic modules into a temporary checkout and compares
four local ``codalu`` worker runs without importing or executing fixture code.
"""

from scenario import Scenario

DRAWING = """from typing import Any, Protocol, TypeVar
class Shape:
    def draw(self) -> None:
        '''Draw on the current canvas.'''
class Circle(Shape):
    def draw(self) -> None:
        '''Draw a circle.'''
class Square(Shape):
    def draw(self) -> None: pass
"""
TARGET = "drawing.Circle.draw"


def redraw(text):
    """Change the canvas guarantee in the example without editing its callers.

    Args:
        text: Original drawing module with Circle.draw's documentation.

    Returns:
        Text with all copies of the fixture's circle promise replaced.
    """
    return text.replace("Draw a circle.", "Draw on a new canvas.")


class PythonProjects(Scenario):
    """Review calls whose meaning can change without an edit to the caller."""

    def drawing(self, body, **options):
        """Run the four temporary indexing modes for a change to Circle.draw.

        Args:
            body: Python source appended to the drawing module in both versions.
            options: Extra checks or view settings passed to Scenario.compare.

        Returns:
            Paired results for the original and edited Python module.
        """
        source = DRAWING + body
        return self.compare(
            {"drawing.py": source}, {"drawing.py": redraw(source)}, [TARGET], **options
        )

    def test_receivers(self):
        """Declared receivers, guards and dead code all affect the review set."""
        result = self.drawing("""
class Child(Circle): pass
class Alien: pass
class Proxy:
    def __getattr__(self, name): return lambda: None
def inherited(x:Child): x.draw()
def exact(x:Circle): x.draw()
def abstract(x:Shape): x.draw()
def disjoint(x:Square|None): x.draw()
def missing(x:Alien): x.draw()
def dynamic(x:Proxy): x.draw()
def unknown(x:Any): x.draw()
def mixed(x:Any|Shape): x.draw()
def strongest(x:Any|Circle|Shape): x.draw()
def guarded(x:Shape):
    if isinstance(x,Circle): x.draw()
def matched(x:Shape):
    match x:
        case Circle(): x.draw()
def dead():
    if False: Circle().draw()
""")
        expected = {
            "inherited": "reaches",
            "exact": "reaches",
            "abstract": "covered",
            "disjoint": "ruled_out",
            "missing": "ruled_out",
            "dynamic": "unknown",
            "unknown": "unknown",
            "mixed": "unknown",
            "strongest": "reaches",
            "guarded": "reaches",
            "matched": "reaches",
            "dead": "reaches",
        }
        self.assert_calls(result, TARGET, [(f"drawing.{k}", v) for k, v in expected.items()])
        self.assertEqual(result.diff["candidates"], [TARGET])
        self.assertEqual(
            result.obligations(),
            {(TARGET, "drawing.Shape.draw"), ("drawing.Square.draw", "drawing.Shape.draw")},
        )

    def test_type_sources(self):
        """Containers, declared results, local copies and class fields keep their origin."""
        result = self.drawing("""
from typing import Union, Optional
class Scene:
    def __init__(self, current: Circle): self.current=current
    @property
    def selected(self) -> Circle: return self.current
    def active(self) -> Circle: return self.selected
class Gallery:
    scene: Scene
    def run(self): self.scene.active().draw()
def build(seed: str) -> Scene: return Scene(Circle())
async def load() -> Circle: return Circle()
async def loaded(): (await load()).draw()
def prop(x:Scene): x.selected.draw()
def field(x:Scene): x.current.draw()
def chain(seed:str): build(seed.strip()).active().draw()
def unpack(pair:tuple[Square,Circle]):
    first,second=pair
    first.draw()
    second.draw()
def elements(items:list[Circle]):
    for item in items: item.draw()
    items[0].draw()
def mapping(items:dict[str, Circle]):
    items["active"].draw()
    for value in items.values(): value.draw()
def nested(items:list[tuple[Circle,Square]]):
    for a,b in items:
        a.draw()
        b.draw()
def local():
    x=Circle()
    y=x
    y.draw()
def optional(x:Optional[Circle]): x.draw()
def union(x:Union[Circle,Square]): x.draw()
def reassigned(x:Square,cond:bool):
    if cond: x=Circle()
    x.draw()
def partial(x:Square,cond:bool):
    if cond: x=untyped()
    x.draw()
""")
        reaches = (
            "Gallery.run loaded prop field chain unpack elements elements mapping "
            "mapping nested local optional union reassigned"
        )
        expected = [("drawing." + name, "reaches") for name in reaches.split()]
        expected += [
            ("drawing.unpack", "ruled_out"),
            ("drawing.nested", "ruled_out"),
            ("drawing.partial", "unknown"),
        ]
        self.assert_calls(result, TARGET, expected)

    def test_type_variables_and_decorators(self):
        """A bound constrains dispatch. An opaque decorator loses return evidence."""
        result = self.drawing("""
from functools import lru_cache
from typing import Callable
Bound=TypeVar("Bound",bound=Shape)
Loose=TypeVar("Loose")
def bound(value:Bound): value.draw()
def loose(value:Loose): value.draw()
def preserves(f:Callable[[],Circle]) -> Callable[[],Circle]: return f
def opaque(f): return f
@preserves
def typed() -> Circle: return Circle()
@opaque
def dynamic() -> Square: return Square()
@lru_cache(maxsize=2)
def cached() -> Circle: return Circle()
def use_typed(): typed().draw()
def use_dynamic(): dynamic().draw()
def use_cached(): cached().draw()
""")
        self.assert_calls(
            result,
            TARGET,
            [
                ("drawing.bound", "covered"),
                ("drawing.loose", "unknown"),
                ("drawing.use_typed", "reaches"),
                ("drawing.use_dynamic", "unknown"),
                ("drawing.use_cached", "reaches"),
            ],
        )

    def test_call_through_parameter_and_decorator(self):
        """A parameter shadowing the target never justifies an exclusion."""
        source = """def upload_key(value):
    '''Store only the digest.'''
    return value
"""
        app = """from api import upload_key as send
def apply(send, data): return send(data)
def sync(data): return apply(send,data)
def never_called(): send("abc")
@send
def wrapped(): pass
def configured(value=send("a")): pass
class Defaults:
    key=send("b")
"""
        review = self.compare(
            {"api.py": source, "app.py": app},
            {"api.py": source.replace("only the digest", "the key")},
            ["api.upload_key"],
        )
        self.assert_calls(
            review,
            "api.upload_key",
            [
                ("app.apply", "unknown"),
                ("app.never_called", "reaches"),
                ("app", "reaches"),
                ("app", "reaches"),
            ],
        )
        self.assertEqual(
            {
                s["on_definition"]
                for s in review.sites("api.upload_key", owner="app")
                if "on_definition" in s
            },
            {"app.Defaults", "app.wrapped", "app.configured"},
        )
        self.assertEqual(
            [s["owner"] for s in review.sites("api.upload_key", kind="reference")], ["app.sync"]
        )

    def test_open_contract_selectors(self):
        """Review a chosen implementation when a promise leaves the change open."""
        result = self.drawing(
            """
class Child(Circle): pass
def register(thing): pass
def construct(): return Circle()
def child(): return Child()
def select(x:Circle): register(x)
def choose(): register(Circle)
def abstract(x:Shape): x.draw()
def implementation(x:Circle): x.draw()
""",
            selectors=True,
        )
        owners = {s["owner"] for s in result.sites(TARGET, kind="select")}
        self.assertEqual(
            owners,
            {"drawing.construct", "drawing.child", "drawing.select", "drawing.choose", "drawing"},
        )
        self.assert_calls(
            result, TARGET, [("drawing.abstract", "covered"), ("drawing.implementation", "reaches")]
        )

    def test_protocol_edges(self):
        """Hand-overs propagate through subprotocols and subclasses; unused matches stay covered."""
        source = (
            DRAWING
            + """
class Drawable(Protocol):
    def draw(self) -> None:
        '''Draw without opening another canvas.'''
class Colored(Drawable, Protocol):
    def color(self) -> str: ...
class Child(Circle):
    def draw(self): pass
def consume(item:Drawable): item.draw()
def relay(item:Colored): consume(item)
def bind(item:Circle): relay(item)
def uncertain(item:Any): relay(item)
"""
        )
        review = self.compare(
            {"drawing.py": source},
            {"drawing.py": source.replace("without", "after")},
            [TARGET, "drawing.Drawable.draw", "drawing.Square.draw"],
        )
        self.assert_calls(review, TARGET, [("drawing.consume", "covered")])
        self.assert_calls(review, "drawing.Square.draw", [("drawing.consume", "covered")])
        bindings = {
            o["implementation"]
            for o in review.impact["obligations"]
            if o["declaration"] == "drawing.Drawable.draw" and o["check"] == "compatibility"
        }
        self.assertEqual(bindings, {TARGET, "drawing.Child.draw"})

    def test_protocol_storage(self):
        """Direct annotated return and collection assignment create hand-over witnesses."""
        source = (
            DRAWING
            + """
class Drawable(Protocol):
    def draw(self) -> None: ...
def frame() -> Drawable: return Circle()
def queue():
    items: list[Drawable] = [Circle()]
    return items
"""
        )
        review = self.compare({"drawing.py": source}, {"drawing.py": redraw(source)}, [TARGET])
        b = next(
            o
            for o in review.bindings[False]["obligations"]
            if o["implementation"] == TARGET and o["declaration"] == "drawing.Drawable.draw"
        )
        self.assertCountEqual(
            [w["location"]["owner"] for w in b["witnesses"]],
            ["drawing.frame", "drawing.queue"],
        )

    def test_constructors(self):
        """A class value can name a subclass, whose constructor may have another signature."""
        source = """class Base:
    def __init__(self): pass
class Child(Base):
    def __init__(self,name): pass
class Inherited(Base): pass
def build(cls:type[Base]): return cls()
def direct(): return Base()
def via_sub(): return Inherited()
"""
        base, child = "app.Base.__init__", "app.Child.__init__"
        result = self.compare(
            {"app.py": source},
            {"app.py": source.replace("(self):", "(self,size=0):")},
            [base, child],
        )
        self.assertEqual(result.obligations(), set())
        self.assertEqual(
            result.answers(base, kind="construct"),
            {"app.build": "reaches", "app.direct": "reaches", "app.via_sub": "reaches"},
        )
        self.assertEqual(result.answers(child, kind="construct"), {"app.build": "unknown"})

    def test_context_and_await(self):
        """Resolve implicit context operations, await and an exception binding."""
        source = """class Item:
    def use(self): pass
class Handle:
    def __enter__(self) -> Item: return Item()
    def __exit__(self,*args): pass
    async def __aenter__(self) -> Item: return Item()
    async def __aexit__(self,*args): pass
    def __await__(self): yield
class Failed(Exception):
    def report(self): pass
def run(h:Handle):
    with h as x: x.use()
async def arun(h:Handle):
    async with h as y: y.use()
    await h
def report():
    try: run(Handle())
    except Failed as e: e.report()
"""
        targets = [
            "app.Handle." + s
            for s in ["__enter__", "__exit__", "__aenter__", "__aexit__", "__await__"]
        ]
        result = self.compare(
            {"app.py": source},
            {"app.py": source.replace("yield", "yield 1")},
            [*targets, "app.Item.use", "app.Failed.report"],
        )
        for i, t in enumerate(targets):
            self.assertEqual(result.answers(t), {"app.run" if i < 2 else "app.arun": "reaches"})
        self.assertEqual(
            result.answers("app.Item.use"), {"app.run": "reaches", "app.arun": "reaches"}
        )
        self.assertEqual(result.answers("app.Failed.report"), {"app.report": "reaches"})

    def test_super_and_convention(self):
        """Cooperative super can reach another branch of a diamond in a subclass."""
        source = """class Root:
    def sync(self): pass
class Left(Root):
    def sync(self): super().sync()
class Right(Root):
    def sync(self): pass
    def __len__(self): return 1
class Both(Left,Right): pass
def fn(x:Right): return len(x)
"""
        targets = ["app.Root.sync", "app.Right.sync", "app.Right.__len__"]
        result = self.compare(
            {"app.py": source}, {"app.py": source.replace("return 1", "return 2")}, targets
        )
        self.assertEqual(
            result.answers(targets[0], expression="super().sync"), {"app.Left.sync": "reaches"}
        )
        self.assertEqual(
            result.answers(targets[1], expression="super().sync"), {"app.Left.sync": "unknown"}
        )
        self.assertIn(("app.Left.sync", "app.Right.sync"), result.obligations())
        self.assertIn((targets[2], "convention.__len__"), result.obligations())
        self.assertEqual(result.sites(targets[2]), [])

    def test_aliased_typevars_and_constrained_bounds(self):
        """Aliased and constrained TypeVars and PEP 695 tuple bounds preserve alternatives."""
        result = self.drawing("""
import typing as t
from typing import TypeVar as TV
TV2 = t.TypeVar
class Triangle:
    def draw(self) -> None: pass
T1 = t.TypeVar("T1", bound=Shape)
T2 = TV("T2", bound=Shape)
T3 = TV2("T3", Circle, Square)
def use_mod(x: T1): x.draw()
def use_alias(x: T2): x.draw()
def use_constrained(x: T3): x.draw()
def use_pep695[T: (Circle, Square)](x: T): x.draw()
def use_quoted[T: ("Circle", "Square")](x: T): x.draw()
def use_unrelated(x: Triangle): x.draw()
""")
        self.assertEqual(
            result.answers(TARGET, kind="call"),
            {
                "drawing.use_mod": "covered",
                "drawing.use_alias": "covered",
                "drawing.use_constrained": "reaches",
                "drawing.use_pep695": "reaches",
                "drawing.use_quoted": "reaches",
                "drawing.use_unrelated": "ruled_out",
            },
        )

    def test_isinstance_aliases_and_unions(self):
        """Builtins-qualified, aliased, and PEP 604 union guards narrow; shadowed ones do not."""
        result = self.drawing("""
import builtins
from builtins import isinstance as isa
class Triangle(Shape):
    def draw(self) -> None: pass
def by_builtins(x: Shape):
    if builtins.isinstance(x, Circle): x.draw()
def by_alias(x: Shape):
    if isa(x, Circle | Triangle): x.draw()
def by_nested(x: Shape):
    if builtins.isinstance(x, (Triangle | Circle, Square)): x.draw()
def shadowed(x: Shape):
    def isinstance(a, b): return False
    if isinstance(x, Circle): x.draw()
""")
        self.assertEqual(
            result.answers(TARGET, kind="call"),
            {
                "drawing.by_builtins": "reaches",
                "drawing.by_alias": "reaches",
                "drawing.by_nested": "reaches",
                "drawing.shadowed": "covered",
            },
        )

    def test_unpacking_and_walrus_bindings(self):
        """Starred, list, attribute unpacking and walrus bindings beat prior confounders."""
        result = self.drawing("""
class Holder:
    def __init__(self):
        self.a = Square()
        self.b = Square()
    def set_pair(self):
        self.a, self.b = (Circle(), Square())
    def use_a(self):
        return self.a.draw()
def starred_head(pair: tuple[Square, Square, Circle]):
    last = Square()
    *head, last = pair
    last.draw()
    head[0].draw()
def starred_mid(pair: tuple[Square, Square, Circle]):
    last = Square()
    first, *mid, last = pair
    first.draw()
    last.draw()
def list_target(pair: tuple[Circle, Square]):
    a = Square()
    [a, b] = pair
    a.draw()
    b.draw()
def loop_starred(rows: list[tuple[Square, Circle]]):
    last = Square()
    for *_, last in rows:
        last.draw()
def loop_list_target(rows: list[tuple[Circle, Square]]):
    a = Square()
    for [a, b] in rows:
        a.draw()
def walrus_branch(cond: bool):
    x = Square()
    if cond and (x := Circle()):
        x.draw()
def walrus_comp(xs: list[Circle]):
    y = Square()
    return [y.draw() for x in xs if (y := x)]
def walrus_inline():
    return (z := Circle()).draw()
""")
        self.assertEqual(
            result.answers(TARGET, kind="call"),
            {
                "drawing.Holder.use_a": "reaches",
                "drawing.starred_head": "reaches",
                "drawing.starred_mid": "reaches",
                "drawing.list_target": "ruled_out",
                "drawing.loop_starred": "reaches",
                "drawing.loop_list_target": "reaches",
                "drawing.walrus_branch": "reaches",
                "drawing.walrus_comp": "reaches",
                "drawing.walrus_inline": "reaches",
            },
        )
        # Verify list_target's first element `a` is reaches and `b` is ruled_out for Circle.
        self.assertCountEqual(
            [
                (s["expression"], s["answer"])
                for s in result.sites(TARGET, owner="drawing.list_target")
            ],
            [("a.draw", "reaches"), ("b.draw", "ruled_out")],
        )
        # Verify starred_mid's `first` is ruled_out (not shifted!) while `last` reaches Circle.
        self.assertCountEqual(
            [
                (s["expression"], s["answer"])
                for s in result.sites(TARGET, owner="drawing.starred_mid")
            ],
            [("first.draw", "ruled_out"), ("last.draw", "reaches")],
        )

    def test_explicit_self_cls_and_staticmethod(self):
        """Honor explicit self/cls annotations and do not auto-type staticmethod params."""
        source = DRAWING + """
from typing import Self
class Holder:
    def draw(self) -> None: pass
    @staticmethod
    def run_static(cls: Circle): cls.draw()
    @staticmethod
    def untyped_static(cls): cls.draw()
    def second_param(self, cls): cls.draw()
    def explicit_self(self: Self): self.draw()
class Mixin:
    def draw(self) -> None: pass
    def go(self: Circle): self.draw()
"""
        result = self.compare(
            {"drawing.py": source},
            {"drawing.py": redraw(source)},
            [TARGET, "drawing.Holder.draw", "drawing.Mixin.draw"],
        )
        self.assertEqual(
            result.answers(TARGET, kind="call"),
            {
                "drawing.Holder.run_static": "reaches",
                "drawing.Holder.untyped_static": "unknown",
                "drawing.Holder.second_param": "unknown",
                "drawing.Holder.explicit_self": "ruled_out",
                "drawing.Mixin.go": "reaches",
            },
        )
        self.assertEqual(
            result.answers("drawing.Holder.draw", kind="call"),
            {
                "drawing.Holder.run_static": "ruled_out",
                "drawing.Holder.untyped_static": "unknown",
                "drawing.Holder.second_param": "unknown",
                "drawing.Holder.explicit_self": "reaches",
                "drawing.Mixin.go": "ruled_out",
            },
        )
        boundary_msgs = {
            d["message"] for d in result.lint["diagnostics"] if d["kind"] == "boundary"
        }
        self.assertIn("missing annotation for cls", boundary_msgs)

    def test_match_or_and_nested_as_patterns(self):
        """Match OR patterns narrow the subject and nested `as` patterns bind inner types."""
        result = self.drawing("""
class Triangle(Shape):
    def draw(self) -> None: pass
class Box:
    item: Shape
def or_match(x: Shape):
    match x:
        case Circle() | Triangle():
            x.draw()
def nested_as_clean(b: Box):
    match b:
        case Box(item=Circle() as c):
            c.draw()
def nested_as_prior(b: Box):
    c = Square()
    match b:
        case Box(item=Circle() as c):
            c.draw()
""")
        self.assertEqual(
            result.answers(TARGET, kind="call"),
            {
                "drawing.or_match": "reaches",
                "drawing.nested_as_clean": "reaches",
                "drawing.nested_as_prior": "reaches",
            },
        )
        square = "drawing.Square.draw"
        square_src = (
            DRAWING
            + """
class Triangle(Shape):
    def draw(self) -> None: pass
class Box:
    item: Shape
def or_match(x: Shape):
    match x:
        case Circle() | Triangle():
            x.draw()
def nested_as_clean(b: Box):
    match b:
        case Box(item=Circle() as c):
            c.draw()
"""
        )
        result_sq = self.compare(
            {"drawing.py": square_src},
            {
                "drawing.py": square_src.replace(
                    "class Square(Shape):\n    def draw(self) -> None: pass",
                    "class Square(Shape):\n    def draw(self) -> None: return 1",
                )
            },
            [square],
        )
        self.assertEqual(
            result_sq.answers(square, kind="call"),
            {"drawing.or_match": "covered", "drawing.nested_as_clean": "ruled_out"},
        )
