"""Keep evidence of compatible use separate from promises a class makes.

The fixtures use a Shape hierarchy and an independent Drawable protocol.
The worker only reads the snippets. Calu decides what any docstring promises
and whether incompatible behavior also contradicts an actual promise.
"""

# The scenario harness adds this checkout's Python client to sys.path.
from scenario import Scenario  # ruff: ignore[unsorted-imports]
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
        self.assertNotIn((CIRCLE, DRAWABLE), changed.obligations())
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

    def test_prose(self):
        """A shared name alone gives no task. A reader can still inspect the possible call."""
        edited = SHAPES.replace("Shapes have a label.", "Every Shape works as a Drawable.")
        r = self.compare({"shapes.py": SHAPES}, {"shapes.py": edited}, [CIRCLE])
        self.assertIn("shapes.Shape", r.diff["candidates"])
        for old in (True, False):
            (site,) = r.sites(CIRCLE, old=old, expression="item.draw")
            self.assertEqual(site["answer"], "unknown")
            self.assertFalse(site["review"])
            self.assertEqual(site["declaration"], DRAWABLE)
            self.assertNotIn((CIRCLE, DRAWABLE), r.obligations(old=old))
        self.assertEqual(r.impact["review_owners"], 0)

    def test_family_test(self):
        """A Shape-typed test supplies evidence for other overrides outside test judgement."""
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
            related = [o for o in r.bindings[old]["obligations"] if o["declaration"] == DRAWABLE]
            self.assertEqual({o["implementation"] for o in related}, expected)
            for o in related:
                self.assertEqual(o["check"], "compatibility")
                self.assertEqual(o["witnesses"][0]["location"]["path"], "tests/test_shapes.py")
            for target in (SHAPE, CIRCLE, SQUARE):
                (site,) = r.sites(target, old=old, expression="item.draw")
                self.assertFalse(site["review"])
                self.assertEqual(site["answer"], "covered" if target in expected else "unknown")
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
        """Locate the untyped argument once, and keep dynamic calls and explicit narrowing."""
        before = (
            SHAPES
            + """
def choose(d): render(d, [])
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
            self.assertEqual(owners, {"shapes.choose", "shapes.dynamic", "shapes.narrow"})
            (site,) = r.sites(CIRCLE, kind="hand_over", old=old)
            self.assertEqual(site["owner"], "shapes.choose")
            self.assertEqual(site["answer"], "unknown")
            self.assertEqual(site["declaration"], DRAWABLE)
            self.assertNotIn((CIRCLE, DRAWABLE), r.obligations(old=old))
        self.assertEqual(r.impact["review_owners"], 3)

    def test_union_keeps_real_uncertainty(self):
        """An open interface mustn't mask a second branch that has no reliable type."""
        source = SHAPES + "def render_any(d: Drawable | Unknown): d.draw([])\n"
        r = self.compare({"shapes.py": source}, {"shapes.py": source + "\n"}, [CIRCLE])
        (use,) = r.sites(CIRCLE, expression="d.draw")
        self.assertEqual(use["answer"], "unknown")
        self.assertTrue(use["review"])
