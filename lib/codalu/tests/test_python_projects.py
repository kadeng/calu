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
        result = self.compare_scenario("python/receivers", [TARGET])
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
        result = self.compare_scenario("python/type_sources", [TARGET])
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
        result = self.compare_scenario("python/type_variables_and_decorators", [TARGET])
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
        review = self.compare_scenario(
            "python/call_through_parameter_and_decorator", ["api.upload_key"]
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
        review = self.compare_scenario(
            "python/protocol_edges", [TARGET, "drawing.Drawable.draw", "drawing.Square.draw"]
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
        targets = [
            "app.Handle." + s
            for s in ["__enter__", "__exit__", "__aenter__", "__aexit__", "__await__"]
        ]
        result = self.compare_scenario(
            "python/context_and_await", [*targets, "app.Item.use", "app.Failed.report"]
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
        result = self.compare_scenario("python/aliased_typevars_and_constrained_bounds", [TARGET])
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
        result = self.compare_scenario("python/isinstance_aliases_and_unions", [TARGET])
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
        result = self.compare_scenario("python/unpacking_and_walrus_bindings", [TARGET])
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
        source = (
            DRAWING
            + """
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
        )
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
        result = self.compare_scenario("python/match_or_and_nested_as_patterns", [TARGET])
        self.assertEqual(
            result.answers(TARGET, kind="call"),
            {
                "drawing.or_match": "reaches",
                "drawing.nested_as_clean": "reaches",
                "drawing.nested_as_prior": "reaches",
            },
        )
        square = "drawing.Square.draw"
        result_sq = self.compare_scenario("python/match_or_and_nested_as_patterns_2", [square])
        self.assertEqual(
            result_sq.answers(square, kind="call"),
            {"drawing.or_match": "covered", "drawing.nested_as_clean": "ruled_out"},
        )
