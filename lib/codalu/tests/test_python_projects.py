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
