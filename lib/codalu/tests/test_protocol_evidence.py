"""Keep evidence of compatible use separate from promises a class makes.

Most fixtures use a Shape hierarchy and an independent Drawable protocol. The last
four tests of ProtocolEvidence and all tests of HandOvers have small projects of their own.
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
        r = self.compare_scenario("python/extra_use_does_not_move_a_finding", [CIRCLE])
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
        r = self.compare_scenario(
            "python/removing_a_method_preserves_the_requirement", [CIRCLE, DRAWABLE]
        )
        (missing,) = r.diff["added_obligations"]
        self.assertEqual(missing["implementation"], "shapes.Circle")
        self.assertEqual(missing["unresolved_member"], "draw")
        self.assertEqual(missing["declaration"], DRAWABLE)
        self.assertEqual(conflict_unit(r.diff, missing), "shapes.Circle")
        self.assertIn((CIRCLE, DRAWABLE), r.obligations(old=True))

    def test_a_nested_class_that_overrides_one_is_not_missing(self):
        """``Order.Meta`` and the ``Meta`` of a mixin are members; no row names one as missing."""
        r = self.compare_scenario("python/overridden_nested_class", ["base.Base.Meta"])
        before = {("models.Order.Meta", "base.Base.Meta"), ("base.Mixin.Meta", "base.Base.Meta")}
        added = {("models.Row.Meta", "base.Base.Meta"), ("models.Row.Meta", "models.Order.Meta")}
        for old, pairs in ((True, before), (False, before | added)):
            rows = r.bindings[old]["obligations"]
            self.assertEqual({(o["implementation"], o["declaration"]) for o in rows}, pairs)
            self.assertEqual([o for o in rows if "unresolved_member" in o], [])

    def test_prose_and_oracle_verdicts(self):
        """Structural matches surface for an LLM oracle and respect bound/excluded verdicts."""
        r = self.compare_scenario("python/prose_and_oracle_verdicts", [CIRCLE])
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
        bound = self.compare_scenario(
            "python/prose_and_oracle_verdicts",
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
        excluded = self.compare_scenario(
            "python/prose_and_oracle_verdicts",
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
        r = self.compare_scenario("python/inline_binding_comment_and_unmatch", [CIRCLE])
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
        """Widening a test's variable from Circle to Shape gives the whole family compatibility."""
        r = self.compare_scenario(
            "python/family_test",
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
        r = self.compare_scenario("python/adding_a_promise", [SHAPE])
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
        r = self.compare_scenario("python/unknown_input", [CIRCLE])
        for old in (True, False):
            owners = {s["owner"] for s in r.sites(CIRCLE, old=old, review=True)}
            self.assertEqual(owners, {"shapes.dynamic", "shapes.narrow"})
            (covered,) = r.sites(CIRCLE, old=old, owner="shapes.elsewhere")
            self.assertEqual(covered["answer"], "covered")
            self.assertIn((CIRCLE, DRAWABLE), r.obligations(old=old))
        self.assertEqual(r.impact["review_owners"], 2)

    def test_union_keeps_real_uncertainty(self):
        """An open interface mustn't mask a second branch that has no reliable type."""
        r = self.compare_scenario("python/union_keeps_real_uncertainty", [CIRCLE])
        (use,) = r.sites(CIRCLE, expression="d.draw")
        self.assertEqual(use["answer"], "unknown")
        self.assertTrue(use["review"])

    def test_attribute_satisfies_protocol_property(self):
        """An instance attribute satisfies a read-only @property on a Protocol (PEP 544)."""
        target = "app.FakeRunner.run"
        r = self.compare_scenario("python/attribute_satisfies_protocol_property", [target])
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
                        "excluded_bindings": [{"provider": "defs.Impl", "protocol": "defs.P2"}]
                    },
                )
                self.assertEqual(
                    r.answers("defs.Impl.m1", expression="x.m1"),
                    {"defs.take_p1": "covered", "defs.take_p2": "covered"},
                )
                self.assertIn(("defs.Impl.m1", "defs.P2.m1"), r.obligations())

    def test_call_shape_pos_or_kw_and_property_order_obligations(self):
        """Positional-or-keyword params match kw-only and read-write property obligations match."""
        r = self.compare_scenario(
            "python/call_shape_pos_or_kw_and_property_order_obligations",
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
        """Cover asyncio.Protocol, attr/alias protocols, __getattr__, and configuration gaps.

        The fixture also declares that HookImpl implements OptionalHooks although its method
        `on_done` is missing. No assertion looks at that pair. The test adds two files to its
        temporary project and starts one more worker with an ambiguous declared binding. One of
        its coverage gaps has to give "missing" or "ambiguous" as the cause.
        """
        r = self.compare_scenario(
            "python/asyncio_protocol_attr_alias_all_optional_getattr_and_ambiguous_config",
            ["app._draw", "app.DrawAlias.draw", "app.NetProto.data_received"],
        )
        # Canvas.draw = _draw is covered through DrawAlias even with AttrOnly present, while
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
                declared_bindings=[{"provider": "Dup", "protocol": "dup1.P"}],
            )
            bindings = w.call("bindings", view=opened["view"])
            self.assertTrue(
                any(
                    "missing" in g["cause"] or "ambiguous" in g["cause"]
                    for g in bindings["coverage_gaps"]
                ),
                bindings["coverage_gaps"],
            )


class HandOvers(Scenario):
    """Check which argument of a call is handed to which protocol slot.

    The provider classes of these fixtures have only one of the protocol's two methods.
    So no structural match reports them, and each obligation comes from a hand-over.
    """

    def assert_providers(self, scenario, expected):
        """Check that the edit adds exactly the expected hand-overs to ``sinks.Sink``.

        Args:
            scenario: Slash-separated scenario path. Its ``after/`` version has the calls.
            expected: Names of the classes in ``sinks`` that are handed over.
        """
        r = self.compare_scenario(scenario, ["sinks.Sink.write"])
        self.assertEqual(r.obligations(old=True), set())
        self.assertEqual(
            r.obligations(),
            {(f"sinks.{name}.write", "sinks.Sink.write") for name in expected}
            | {(f"sinks.{name}", "sinks.Sink.close") for name in expected},
        )

    def test_explicit_constructor_calls(self):
        """A subclass hands an object over with super() or the name of its base class.

        The constructor that runs decides: Masking hides the slot of its base class, and
        Joined puts Sibling behind Cooperative.
        """
        self.assert_providers(
            "python/constructor_hand_over",
            {
                "BySuper",
                "ByNamedSuper",
                "ByKeyword",
                "ByClassName",
                "ByInheritedInit",
                "ByNew",
                "BySibling",
            },
        )

    def test_generated_constructor_calls(self):
        """A generated __init__ takes part in the lookup like a written one.

        Masking generates one that hides the slot of its base class. Plain generates none, so
        its base class gets the object. The options of Open are unknown, so both count.
        """
        self.assert_providers(
            "python/dataclass_constructor_hand_over",
            {
                "BySuper",
                "ByKeyword",
                "ByClassName",
                "ByInherited",
                "ByConstruction",
                "ByPostInit",
                "KeywordOnly",
                "PastPlain",
                "Uncertain",
            },
        )

    def test_typescript_super_calls(self):
        """super(...) hands over to the nearest base constructor and to no further one."""
        self.assert_providers("typescript/constructor_hand_over", {"Direct", "Inherited"})

    def test_tuples(self):
        """Optional tuple slots take part, and tuples of one length pair by position.

        The comparison before AfterComparison makes its position uncertain, so every slot
        counts.
        """
        self.assert_providers(
            "python/tuple_hand_over",
            {
                "OptionalFirst",
                "OptionalLast",
                "Nested",
                "LiteralSink",
                "DeclaredSink",
                "VariadicFirst",
                "VariadicLast",
                "AfterSpread",
                "AfterComparison",
            },
        )

    def test_receivers_and_spreads(self):
        """An explicit self takes a position, and a spread argument any number of them."""
        self.assert_providers(
            "python/argument_positions_hand_over",
            {
                "ByClass",
                "ByChild",
                "ByInstance",
                "ToBuild",
                "ToSend",
                "AfterSpread",
                "BeforeSpread",
            },
        )

    def test_typescript_spreads(self):
        """An argument after ...values can fill each later position, but no earlier one."""
        self.assert_providers("typescript/spread_hand_over", {"AfterSpread", "BeforeSpread"})
