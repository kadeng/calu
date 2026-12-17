"""Keep evidence of compatible use separate from promises a class makes.

The fixtures use a Shape hierarchy and an independent Drawable protocol.
The worker only reads the snippets. Calu decides what any docstring promises
and whether incompatible behavior also contradicts an actual promise.
"""

# The scenario harness adds this checkout's Python client to sys.path.
from scenario import Scenario, Worker  # ruff: ignore[unsorted-imports]
from codalu import conflict_unit

SHAPES = """from typing import Protocol
class Drawable(Protocol):
    def draw(self, canvas: list[str]) -> None:
        '''Append one label without replacing previous entries.'''
        ...
class Shape:
    '''Shapes have a label.'''
    def draw(self, canvas: list[str]) -> None: canvas.append("shape")
class Circle(Shape):
    def draw(self, canvas: list[str]) -> None: canvas.append("circle")
class Square(Shape):
    def draw(self, canvas: list[str]) -> None: canvas.append("square")
def render(item: Drawable, canvas: list[str]) -> None:
    item.draw(canvas)
"""
TEST = """from shapes import Circle, Shape, render

def test_shape_preserves_drawing() -> None:
    shape: Shape = Circle()
    canvas = ["previous"]
    render(shape, canvas)
    assert canvas == ["previous", "circle"]
"""
CIRCLE, SQUARE, SHAPE, DRAWABLE = [
    f"shapes.{cls}.draw" for cls in ("Circle", "Square", "Shape", "Drawable")
]


class ProtocolEvidence(Scenario):
    """Check both what might execute and which unit needs a reviewer."""

    def test_many_uses_one_conflict(self):
        """Keep all 300 witnesses while identifying one edit and both possible repairs."""
        clients = "".join(f"def display_{i}(shape: Shape): render(shape, [])\n" for i in range(300))
        original = SHAPES + clients
        broken = original.replace('canvas.append("circle")', "canvas.clear()")
        r = self.compare({"shapes.py": original}, {"shapes.py": broken}, [CIRCLE])
        current, previous = [
            next(
                o
                for o in r.impact["obligations"]
                if o["view"] == r.impact[version] and o["declaration"] == DRAWABLE
            )
            for version in ("view", "old")
        ]
        self.assertEqual(len(current["witnesses"]), 300)
        self.assertEqual(r.impact["review_owners"], 0)
        self.assertEqual(conflict_unit(r.diff, current), CIRCLE)
        with self.assertRaises(ValueError):
            conflict_unit(r.diff, previous)

        # The reviewer can accept the implementation again after this edit.
        fixed = self.compare({"shapes.py": broken}, {"shapes.py": original}, [CIRCLE])
        self.assertIn(CIRCLE, fixed.diff["candidates"])
        self.assertIn((CIRCLE, DRAWABLE), fixed.obligations())
        # Or narrow all uses to types that still meet the requirement.
        narrowed = broken.replace("shape: Shape", "shape: Square")
        changed = self.compare({"shapes.py": broken}, {"shapes.py": narrowed}, [CIRCLE])
        self.assertIn((SQUARE, DRAWABLE), changed.obligations())
        circle_ob = next(
            o
            for o in changed.bindings[False]["obligations"]
            if (o["implementation"], o["declaration"]) == (CIRCLE, DRAWABLE)
        )
        self.assertEqual(circle_ob["check"], "potential")
        self.assertIn((CIRCLE, SHAPE), changed.obligations())
        self.assertIn(CIRCLE, [o["implementation"] for o in changed.diff["removed_obligations"]])

    def test_edit_that_binds_the_pair(self):
        """Find a new use, tightened parameter or changed promise without guessing order."""
        call = "def display(shape: Shape): render(shape, [])\n"
        broken = SHAPES.replace('canvas.append("circle")', "canvas.clear()")
        after = broken + call
        weaker = after.replace("Append one label without replacing previous entries.", "Draw.")
        for before, unit in (
            (broken, "shapes.display"),
            (after.replace("item: Drawable", "item: object"), "shapes.render"),
            (weaker, DRAWABLE),
            (weaker.replace("canvas.clear()", 'canvas.append("circle")'), None),
            (after + "def unrelated(): pass\n", None),
        ):
            with self.subTest(expected=unit):
                r = self.compare({"shapes.py": before}, {"shapes.py": after}, [CIRCLE, DRAWABLE])
                (binding,) = [
                    o
                    for o in r.impact["obligations"]
                    if o["view"] == r.impact["view"]
                    and o["implementation"] == CIRCLE
                    and o["declaration"] == DRAWABLE
                ]
                self.assertEqual(conflict_unit(r.diff, binding), unit)

    def test_extra_use_does_not_move_a_finding(self):
        """Additional evidence for an existing agreement leaves attribution alone."""
        before = SHAPES + "def display(shape: Shape): render(shape, [])\n"
        after = before + "def preview(shape: Shape): render(shape, [])\n"
        r = self.compare({"shapes.py": before}, {"shapes.py": after}, [CIRCLE])
        self.assertFalse(r.diff["added_obligations"])
        (binding,) = [
            o
            for o in r.impact["obligations"]
            if o["view"] == r.impact["view"] and o["declaration"] == DRAWABLE
        ]
        self.assertEqual(len(binding["witnesses"]), 2)
        self.assertIsNone(conflict_unit(r.diff, binding))

    def test_removing_a_method_preserves_the_requirement(self):
        """Ask about a missing method as long as callers still supply its class."""
        before = SHAPES.replace("class Circle(Shape)", "class Circle")
        before += "def display(circle: Circle): render(circle, [])\n"
        after = before.replace(
            'def draw(self, canvas: list[str]) -> None: canvas.append("circle")', "pass"
        )
        r = self.compare({"shapes.py": before}, {"shapes.py": after}, [CIRCLE, DRAWABLE])
        (missing,) = r.diff["added_obligations"]
        self.assertEqual(missing["implementation"], "shapes.Circle")
        self.assertEqual(missing["unresolved_member"], "draw")
        self.assertEqual(missing["declaration"], DRAWABLE)
        self.assertEqual(conflict_unit(r.diff, missing), "shapes.Circle")
        self.assertIn((CIRCLE, DRAWABLE), r.obligations(old=True))

    def test_prose_and_oracle_verdicts(self):
        """Structural matches surface once for an LLM oracle and respect bound/excluded verdicts."""
        edited = SHAPES.replace("Shapes have a label.", "Every Shape works as a Drawable.")
        r = self.compare({"shapes.py": SHAPES}, {"shapes.py": edited}, [CIRCLE])
        self.assertIn("shapes.Shape", r.diff["candidates"])
        for old in (True, False):
            (site,) = r.sites(CIRCLE, old=old, expression="item.draw")
            self.assertEqual(site["answer"], "covered")
            self.assertEqual(site["declaration"], DRAWABLE)
            self.assertTrue(
                any(
                    m["provider"] == "shapes.Circle" and m["protocol"] == "shapes.Drawable"
                    for m in r.impact["protocol_matches"]
                )
            )
        # Oracle confirms Shape implements Drawable -> whole family is bound as conformance.
        bound = self.compare(
            {"shapes.py": SHAPES},
            {"shapes.py": edited},
            [CIRCLE, SQUARE],
            settings={
                "declared_bindings": [{"provider": "shapes.Shape", "protocol": "shapes.Drawable"}]
            },
        )
        self.assertEqual(bound.impact["protocol_matches"], [])
        for target in (CIRCLE, SQUARE):
            ob = next(
                o
                for o in bound.bindings[False]["obligations"]
                if (o["implementation"], o["declaration"]) == (target, DRAWABLE)
            )
            self.assertEqual(ob["check"], "conformance")
            self.assertEqual(ob["witnesses"][0]["kind"], "declared")
        # Oracle marks Shape unrelated -> family is ruled out with no obligations or matches.
        excluded = self.compare(
            {"shapes.py": SHAPES},
            {"shapes.py": edited},
            [CIRCLE],
            settings={
                "excluded_bindings": [{"provider": "shapes.Shape", "protocol": "shapes.Drawable"}]
            },
        )
        self.assertEqual(excluded.impact["protocol_matches"], [])
        self.assertNotIn((CIRCLE, DRAWABLE), excluded.obligations())
        (site,) = excluded.sites(CIRCLE, expression="item.draw")
        self.assertEqual(site["answer"], "ruled_out")

    def test_inline_binding_comment_and_unmatch(self):
        """An inline `# codalu: implements` comment binds the family; breaking it unmatches."""
        before = SHAPES.replace(
            "class Shape:\n",
            "# codalu: implements Drawable\nclass Shape:\n",
        )
        after = before.replace(
            'def draw(self, canvas: list[str]) -> None: canvas.append("circle")',
            'def draw(self, canvas: list[str], extra: int) -> None: canvas.append("circle")',
        )
        r = self.compare({"shapes.py": before}, {"shapes.py": after}, [CIRCLE])
        ob = next(
            o
            for o in r.bindings[True]["obligations"]
            if (o["implementation"], o["declaration"]) == (CIRCLE, DRAWABLE)
        )
        self.assertEqual(ob["check"], "conformance")
        self.assertEqual(ob["witnesses"][0]["kind"], "comment")
        self.assertEqual(r.bindings[True]["protocol_matches"], [])
        (unmatch,) = r.diff["protocol_unmatches"]
        self.assertEqual(unmatch["provider"], "shapes.Circle")
        self.assertEqual(unmatch["protocol"], "shapes.Drawable")
        self.assertTrue(unmatch["was_bound"])
        self.assertEqual(unmatch["mismatched_members"], ["draw"])

    def test_family_test(self):
        """A Shape-typed test upgrades the family from potential to compatibility."""
        narrow = TEST.replace("shape: Shape", "shape: Circle")
        files = {"src/shapes.py": SHAPES, "tests/test_shapes.py": narrow}
        r = self.compare(
            files,
            {"tests/test_shapes.py": TEST},
            [SHAPE, CIRCLE, SQUARE, DRAWABLE],
            settings={
                "analysis": ["src", "tests"],
                "source_roots": ["src"],
                "test_roots": ["tests"],
                "judgement": ["src"],
            },
        )
        for old, expected in [(True, {CIRCLE}), (False, {SHAPE, CIRCLE, SQUARE})]:
            related = [
                o
                for o in r.bindings[old]["obligations"]
                if o["declaration"] == DRAWABLE and o["check"] == "compatibility"
            ]
            self.assertEqual({o["implementation"] for o in related}, expected)
            for o in related:
                self.assertEqual(o["witnesses"][0]["location"]["path"], "tests/test_shapes.py")
            for target in (SHAPE, CIRCLE, SQUARE):
                (site,) = r.sites(target, old=old, expression="item.draw")
                self.assertFalse(site["review"])
                self.assertEqual(site["answer"], "covered")
            (site,) = r.sites(DRAWABLE, old=old, expression="item.draw")
            self.assertTrue(site["review"])
            self.assertEqual(site["answer"], "reaches")
        self.assertFalse(any(s["path"].startswith("tests/") for s in r.impact["sites"]))

    def test_adding_a_promise(self):
        """An explicit base changes the question even when a structural use survives."""
        before = SHAPES + "def example(): render(Shape(), [])\n"
        after = before.replace("class Shape:", "class Shape(Drawable):")
        r = self.compare({"shapes.py": before}, {"shapes.py": after}, [SHAPE])
        for key, check in [
            ("removed_obligations", "compatibility"),
            ("added_obligations", "conformance"),
        ]:
            (row,) = [
                o
                for o in r.diff[key]
                if (o["implementation"], o["declaration"]) == (SHAPE, DRAWABLE)
            ]
            self.assertEqual(row["check"], check)
        self.assertEqual({w["kind"] for w in row["witnesses"]}, {"inheritance", "hand_over"})

    def test_unknown_input(self):
        """Dynamic calls and narrowing need review; structural matches cover protocols."""
        before = (
            SHAPES
            + """
def elsewhere(d: Drawable): d.draw([])
def dynamic(d): d.draw([])
def narrow(d: Drawable):
    if isinstance(d, Circle): d.draw([])
"""
        )
        after = before.replace('canvas.append("circle")', "canvas.clear()")
        r = self.compare({"shapes.py": before}, {"shapes.py": after}, [CIRCLE])
        for old in (True, False):
            owners = {s["owner"] for s in r.sites(CIRCLE, old=old, review=True)}
            self.assertEqual(owners, {"shapes.dynamic", "shapes.narrow"})
            (covered,) = r.sites(CIRCLE, old=old, owner="shapes.elsewhere")
            self.assertEqual(covered["answer"], "covered")
            self.assertIn((CIRCLE, DRAWABLE), r.obligations(old=old))
        self.assertEqual(r.impact["review_owners"], 2)

    def test_union_keeps_real_uncertainty(self):
        """An open interface mustn't mask a second branch that has no reliable type."""
        source = SHAPES + "def render_any(d: Drawable | Unknown): d.draw([])\n"
        r = self.compare({"shapes.py": source}, {"shapes.py": source + "\n"}, [CIRCLE])
        (use,) = r.sites(CIRCLE, expression="d.draw")
        self.assertEqual(use["answer"], "unknown")
        self.assertTrue(use["review"])

    def test_attribute_satisfies_protocol_property(self):
        """An instance attribute satisfies a read-only @property on a Protocol (PEP 544)."""
        source = """from typing import Protocol

class Runner(Protocol):
    @property
    def mode(self) -> str: ...
    def run(self) -> int: ...

class FakeRunner:
    def __init__(self) -> None:
        self.mode: str = "auto"
    def run(self) -> int:
        return 1

def start(r: Runner) -> int:
    return r.run()
"""
        target = "app.FakeRunner.run"
        r = self.compare(
            {"app.py": source}, {"app.py": source.replace("return 1", "return 2")}, [target]
        )
        self.assertEqual(r.answers(target, expression="r.run"), {"app.start": "covered"})
        self.assertIn((target, "app.Runner.run"), r.obligations())
        self.assertTrue(
            any(
                m["provider"] == "app.FakeRunner" and m["protocol"] == "app.Runner"
                for m in r.bindings[False]["protocol_matches"]
            )
        )

    def test_transitive_protocol_transfers_order_independent(self):
        """Iterate transitive protocol transfers to fixed point regardless of filename order."""
        defs = """from typing import Protocol
class P1(Protocol):
    def m1(self): ...
class P2(Protocol):
    def m1(self): ...
class Impl:
    def m1(self): pass
def take_p1(x: P1): x.m1()
def take_p2(x: P2): x.m1()
"""
        for prev_files, forward_name, supply_name in [
            ({}, "a_forward.py", "z_supply.py"),
            ({"a_forward.py": None, "z_supply.py": None}, "z_forward.py", "a_supply.py"),
        ]:
            for old_name in prev_files:
                (self.root / old_name).unlink(missing_ok=True)
            with self.subTest(forward_name=forward_name, supply_name=supply_name):
                files = {
                    "defs.py": defs,
                    forward_name: "from defs import P1, take_p2\ndef fwd(x: P1): take_p2(x)\n",
                    supply_name: "from defs import Impl, take_p1\ndef feed(): take_p1(Impl())\n",
                }
                r = self.compare(
                    files,
                    {"defs.py": defs + "\n"},
                    ["defs.Impl.m1"],
                    settings={
                        "excluded_bindings": [
                            {"provider": "defs.Impl", "protocol": "defs.P2"}
                        ]
                    },
                )
                self.assertEqual(
                    r.answers("defs.Impl.m1", expression="x.m1"),
                    {"defs.take_p1": "covered", "defs.take_p2": "covered"},
                )
                self.assertIn(("defs.Impl.m1", "defs.P2.m1"), r.obligations())

    def test_call_shape_pos_or_kw_and_property_order_obligations(self):
        """Positional-or-keyword params match kw-only and read-write property obligations match."""
        source = """from typing import Protocol

class Sender(Protocol):
    def send(self, *, msg: str) -> None: ...

class ConcreteSender:
    def send(self, msg: str) -> None: pass

class HasVal(Protocol):
    @property
    def val(self) -> int: ...
    @val.setter
    def val(self, v: int) -> None: ...

class BaseVal:
    @property
    def val(self) -> int: return 1

class ReverseVal(BaseVal):
    @BaseVal.val.setter
    def val(self, v: int) -> None: pass
    @property
    def val(self) -> int: return super().val

def run(s: Sender, h: HasVal) -> int:
    s.send(msg="hi")
    h.val = 5
    return h.val
"""
        r = self.compare(
            {"app.py": source},
            {"app.py": source.replace("return 1", "return 2")},
            [
                "app.ConcreteSender.send",
                "app.ReverseVal.val",
                "app.ReverseVal.val#2",
                "app.BaseVal.val",
            ],
        )
        self.assertEqual(
            r.answers("app.ConcreteSender.send", expression="s.send"),
            {"app.run": "covered"},
        )
        self.assertIn(("app.ConcreteSender.send", "app.Sender.send"), r.obligations())
        # Setter-before-getter order in ReverseVal must emit obligations for BOTH setter and getter!
        self.assertIn(("app.ReverseVal.val", "app.HasVal.val#2"), r.obligations())
        self.assertIn(("app.ReverseVal.val#2", "app.HasVal.val"), r.obligations())
        self.assertEqual(
            r.answers("app.BaseVal.val", expression="super().val"),
            {"app.ReverseVal.val#2": "reaches"},
        )

    def test_asyncio_protocol_attr_alias_all_optional_getattr_and_ambiguous_config(self):
        """Cover asyncio.Protocol, attr/alias protocols, optional hooks, __getattr__, and gaps."""
        source = """import asyncio
from typing import Protocol

def _draw(self) -> None: pass

class NetProto(asyncio.Protocol):
    def data_received(self, data: bytes) -> None: pass

class AttrOnly(Protocol):
    flag: bool

class DrawAlias(Protocol):
    def draw(self) -> None: ...

class Canvas:
    flag: bool = True
    draw = _draw

class DynBase:
    def __getattr__(self, name: str): return lambda: None

class DynChild(DynBase):
    pass

class OptionalHooks(Protocol):
    def on_done(self) -> None: ...

# codalu: implements OptionalHooks
class HookImpl:
    pass

def use(d: DrawAlias, a: AttrOnly) -> None:
    d.draw()

def use_hooks(h: OptionalHooks) -> None:
    pass

def call_dyn(d: DynChild) -> None:
    d.draw()

use_hooks(HookImpl())
"""
        r = self.compare(
            {"app.py": source},
            {
                "app.py": source.replace(
                    "def _draw(self) -> None: pass", "def _draw(self) -> None: return None"
                )
            },
            ["app._draw", "app.DrawAlias.draw", "app.NetProto.data_received"],
        )
        # Canvas.draw = _draw reaches via DrawAlias even with AttrOnly present, while
        # DynChild degrades safely to unknown rather than false ruled_out.
        self.assertEqual(
            r.answers("app._draw", expression="d.draw"),
            {"app.use": "covered", "app.call_dyn": "unknown"},
        )
        self.assertIn(("app._draw", "app.DrawAlias.draw"), r.obligations())
        # asyncio.Protocol must NOT appear as a structural protocol match!
        self.assertFalse(
            any(m["protocol"] == "app.NetProto" for m in r.bindings[False]["protocol_matches"])
        )
        # DynChild inherits DynBase.__getattr__, so d.draw() degrades to unknown (never
        # ruled_out against DrawAlias)!
        self.assertEqual(
            r.answers("app.DrawAlias.draw", owner="app.call_dyn"),
            {"app.call_dyn": "unknown"},
        )
        # Ambiguous/missing configured declared_bindings emits an explicit coverage gap.
        from scenario import BINARY as BIN

        (self.root / "dup1.py").write_text(
            "class Dup:\n    def m(self): pass\n"
            "from typing import Protocol\nclass P(Protocol):\n    def m(self): ...\n"
        )
        (self.root / "dup2.py").write_text("class Dup:\n    def m(self): pass\n")
        with Worker(BIN) as w:
            opened = w.call(
                "open",
                root=str(self.root),
                declared_bindings=[
                    {"provider": "Dup", "protocol": "dup1.P"}
                ],
            )
            bindings = w.call("bindings", view=opened["view"])
            self.assertTrue(
                any(
                    "missing" in g["cause"] or "ambiguous" in g["cause"]
                    for g in bindings["coverage_gaps"]
                ),
                bindings["coverage_gaps"],
            )
