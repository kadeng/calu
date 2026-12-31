"""C# projects for comparing two snapshots, without a build tool or a C# compiler.

Each test compares four local ``codalu`` workers on a scenario of ``test-scenarios/csharp``, or
in ``Texts`` on files written in the test, and never compiles or runs them. ``Save`` of the
class ``Store`` in ``Store.cs`` of the namespace ``Shop`` is ``Shop.StoreCs.Store.Save``.

The expected callers were compared with those that the C# compiler gives for the same files when
the tests were written. The scenarios name a class ``Missing`` that doesn't exist, for values of
unknown type.
"""

from jvm import JvmScenario
from scenario import load_scenario


class Members(JvmScenario):
    """Decide a method by the type it is called on."""

    def test_dispatch(self):
        """A call through an interface is covered by its contract.

        A call on the class reaches its method, and one on a subclass with ``override`` doesn't.
        An unrelated class with the same method is ruled out. A variable has its type from
        ``foreach``, a pattern or a deconstruction.
        """
        circle, shape = "Shapes.CircleCs.Circle.Draw", "Shapes.ShapeCs.IShape.Draw"
        ring, label = "Shapes.DiscCs.Ring.Draw", "Shapes.LabelCs.Label.Draw"
        review = self.compare_scenario("csharp/members", [circle, shape, ring, label])
        self.assertEqual({u["id"] for u in review.diff["units"]}, {circle})
        through_shape = "IShape.Twice IShape.Twice Uses.OnBounded Uses.OnContract"
        on_circle = (
            "Uses.OnChecked Uses.OnChecked Uses.OnChecked Uses.OnField Uses.OnField "
            "Uses.OnItems Uses.OnItems"
        )
        on_disc = "Disc.Both Uses.OnSubclass"
        on_label = "Uses.OnChecked Uses.OnItems Uses.OnItems Uses.OnOther"
        for target, expected in {
            circle: {
                "covered": through_shape,
                "ruled_out": f"{on_label} Uses.OnRing",
            },
            shape: {
                "reaches": through_shape,
                "ruled_out": f"{on_circle} {on_disc} {on_label} Uses.OnRing Ring.Draw",
            },
            ring: {
                "reaches": "Uses.OnRing",
                "covered": f"{through_shape} {on_circle}",
                "ruled_out": f"{on_disc} {on_label} Ring.Draw",
            },
            label: {
                "reaches": on_label,
                "ruled_out": f"{through_shape} {on_circle} {on_disc} Uses.OnRing Ring.Draw",
            },
        }.items():
            for answer in ("reaches", "covered", "ruled_out"):
                with self.subTest(target=target, answer=answer):
                    if (target, answer) != (circle, "reaches"):
                        self.assertEqual(
                            self.uses(review, target, answer, old=False),
                            sorted(expected.get(answer, "").split()),
                        )
            self.assertEqual(self.uses(review, target, "unknown", old=False), ["Uses.OnUnknown"])
        # A place that takes a circle where a shape without documentation is wanted counts too.
        called = self.uses(review, circle, "reaches", old=False, kind="call")
        self.assertEqual(called, sorted(f"{on_circle} {on_disc} Ring.Draw".split()))

    def test_what_is_not_overridden(self):
        """``new`` and ``private`` make another method of the same name."""
        circle, disc, label = [
            f"Shapes.{name}.Fill" for name in ("CircleCs.Circle", "DiscCs.Disc", "LabelCs.Label")
        ]
        resets = ["Shapes.CircleCs.Circle.Reset", "Shapes.DiscCs.Disc.Reset"]
        review = self.compare_scenario("csharp/members", [circle, disc, label, *resets])
        on_circle = "Circle.GetEnumerator Disc.Both Uses.OnRing"
        on_disc, on_label = "Disc.Both Uses.OnSubclass", "Uses.OnOther"
        self.assert_uses(review, circle, reaches=on_circle, ruled_out=f"{on_disc} {on_label}")
        self.assert_uses(review, disc, reaches=on_disc, ruled_out=f"{on_circle} {on_label}")
        self.assert_uses(review, label, reaches=on_label, ruled_out=f"{on_circle} {on_disc}")
        self.assert_uses(review, resets[0], reaches="Circle.Draw", ruled_out="Disc.Both")
        self.assert_uses(review, resets[1], reaches="Disc.Both", ruled_out="Circle.Draw")

    def test_interfaces_with_types(self):
        """``Handle(string)`` implements ``Handle(T)``, and a member can be the interface's own."""
        handle, declared = "Shapes.CircleCs.Circle.Handle", "Shapes.ShapeCs.IHandler.Handle"
        walk = "Shapes.CircleCs.Circle.GetEnumerator"
        review = self.compare_scenario("csharp/members", [handle, declared, walk, f"{walk}#2"])
        self.assertEqual(self.uses(review, handle, "covered", old=False), ["Uses.Handled"])
        self.assertIn("Uses.Handled", self.uses(review, handle, "reaches", old=False))
        self.assert_uses(review, declared, reaches="Uses.Handled", ruled_out="Uses.Handled")
        self.assertIn((handle, declared), review.obligations())
        on_items = "Uses.OnItems Uses.OnItems"
        self.assert_uses(
            review, walk, reaches="Circle.GetEnumerator#2 Uses.Walked", ruled_out=on_items
        )
        self.assert_uses(
            review, f"{walk}#2", ruled_out=f"Circle.GetEnumerator#2 Uses.Walked {on_items}"
        )


class Names(JvmScenario):
    """Look up a name through classes, namespaces and files."""

    def test_parts_of_a_class(self):
        """Files with ``partial`` share their members, base classes and callers."""
        store, other = "Shop.StoreCs.Store", "Shop.Store_LoadingCs"
        targets = [f"{store}.Save", f"{store}.Count", f"{other}.Other.Count"]
        targets += [f"{other}.Store.Load", "Shop.BaseCs.ILoads.Load", "Shop.BaseCs.Base.Audit"]
        targets += [f"{store}.Row.Size", f"{other}.Store.Row.Weight"]
        targets += [store, f"{other}.Store", f"{store}.Row", f"{other}.Store.Row"]
        review = self.compare_scenario("csharp/parts", targets)
        save, count, unrelated, load, declared, audit, size, weight, *classes = targets
        self.assert_uses(review, save, reaches="App.Run Store.Load")
        self.assert_uses(review, count, reaches="Store.Load Store.Save", ruled_out="Other.Run")
        self.assert_uses(review, unrelated, reaches="Other.Run", ruled_out="Store.Load Store.Save")
        self.assert_uses(review, load, reaches="App.Run Special.Checked", covered="App.Run")
        self.assert_uses(review, declared, reaches="App.Run", ruled_out="App.Run Special.Checked")
        self.assert_uses(review, audit, reaches="Special.Checked Store.Load Store.Save")
        self.assert_uses(review, size, reaches="App.Nested Store.Load")
        self.assert_uses(review, weight, reaches="Store.Row.Size")
        for part in classes[:2]:
            self.assert_uses(review, part, reaches="Special")
        for part in classes[2:]:
            self.assert_uses(review, part, reaches="Store.Load")

    def test_namespaces(self):
        """The namespace around a place comes before a ``global using``.

        One file can have several namespaces, and only the one around the place counts.
        """
        shared, own = "Shared.ClockCs.Clock.Now", "Shop.RulesCs.Tools.Clock.Now"
        review = self.compare_scenario("csharp/names", [shared, own])
        of_shop = "App.Full App.Full App.Relative Tools.Inner.Deep.Outer"
        self.assert_uses(review, shared, reaches="App.Shared", ruled_out=of_shop)
        self.assert_uses(review, own, reaches=of_shop, ruled_out="App.Shared")

    def test_types_of_one_name(self):
        """``Rule``, ``Rule<T>`` and ``Rule<T, TValue>`` are three classes.

        A property can have the name of its type, and then the name means both.
        """
        rule = "Shop.RulesCs.Rules.Rule"
        color = "Shared.ClockCs.Color"
        targets = [f"{rule}.Check", f"{rule}#2.Check", f"{rule}#3.Test", f"{rule}.Limit"]
        targets += [f"{color}.Red", f"{color}.Mix"]
        review = self.compare_scenario("csharp/names", [*targets, rule, f"{rule}#2", color])
        of_one = "App.One App.Two Rules.Rule#3.Test"
        self.assert_uses(review, targets[0], reaches="App.Plain", ruled_out=of_one)
        self.assert_uses(review, targets[1], reaches=of_one, ruled_out="App.Plain")
        self.assert_uses(review, targets[2], reaches="App.Two")
        self.assert_uses(review, targets[3], reaches="App.Plain App.Plain")
        self.assert_uses(review, targets[4], reaches="App.SameName")
        self.assert_uses(review, targets[5], reaches="App")
        plain = self.uses(review, rule, "reaches", old=False, kind="reference")
        self.assertEqual(plain, ["App.Plain", "App.Plain"])
        self.assertNotIn("App.Plain", self.uses(review, f"{rule}#2", "reaches", old=False))
        self.assertIn("App", self.uses(review, color, "reaches", old=False))

    def test_extension_methods(self):
        """An extension method comes from an opened static class and after the type's own.

        The class can also be named, and then the object is the first argument.
        """
        formats, hidden = "Texts.ExtensionsCs.Formats", "Hidden.ExtensionsCs.Others.Show"
        number, money = f"{formats}.Show", f"{formats}.Show#2"
        totals = [f"{formats}.Total", "Texts.ExtensionsCs.Money.Total"]
        review = self.compare_scenario("csharp/extensions", [number, money, hidden, *totals])
        of_number = "Formats.Show#2 Uses.OnNumber Uses.OnNumber"
        of_money = "Formats.Plain Uses.OnMoney Uses.OnMoney"
        of_hidden = "Alone.OnMoney Shown.OnMoney"
        # `Formats.Show(money)` and `Formats.Show(3, "m")`: the first one is not told apart.
        self.assert_uses(
            review,
            number,
            reaches=f"{of_number} Uses.AsFunction Uses.AsFunction",
            unknown="Uses.Chained",
            ruled_out=f"{of_money} {of_hidden}",
        )
        self.assert_uses(
            review,
            money,
            reaches=f"{of_money} Uses.AsFunction",
            unknown="Uses.Chained",
            ruled_out=f"{of_number} {of_hidden} Uses.AsFunction",
        )
        self.assert_uses(
            review,
            hidden,
            reaches=of_hidden,
            ruled_out=f"{of_number} {of_money} Uses.AsFunction Uses.AsFunction Uses.Chained",
        )
        for target in totals:
            self.assert_uses(review, target, reaches="Uses.OwnFirst", ruled_out="Uses.OwnFirst")


class Calls(JvmScenario):
    """Match calls with methods and constructors."""

    def test_overloads(self):
        """The types of the arguments tell overloads apart, if they are known for certain.

        Names and defaults of parameters count, ``int?`` is another type than ``int``, a private
        overload is none for other classes, and a new overload in a subclass is none for an
        object of the base class. A value of unknown type can be given to each of them.
        """
        name = "App.PrinterCs.Printer.Print"
        uses = {
            name: "Uses.Subclass Uses.Text Uses.Text Uses.Text",
            f"{name}#2": "Uses.Maybe Uses.Maybe Uses.Number Uses.Number Uses.Sign",
            f"{name}#3": "Uses.Maybe",
            f"{name}#4": "Uses.Big Uses.Big",
            f"{name}#5": "Uses.OfThing Uses.OfThing",
            f"{name}#6": "Uses.Any Uses.Any",
            f"{name}#7": "Uses.Row",
            f"{name}#8": "Uses.Row",
            f"{name}#9": "Uses.Named Uses.Time Uses.Time",
            f"{name}#10": "Printer.Own",
            "App.PrinterCs.Loud.Print": "Uses.Subclass",
        }
        one_argument = [f"{name}{number}" for number in ("", *(f"#{i}" for i in range(2, 7)))]
        one_argument.append(f"{name}#9")
        review = self.compare_scenario("csharp/overloads", list(uses))
        every = [use for own in uses.values() for use in own.split()]
        for target, own in uses.items():
            others = list(every)
            for use in own.split():
                others.remove(use)
            unclear = "Uses.Unknown"
            if target in one_argument:
                own = f"{own} {unclear}"
            else:
                others.append(unclear)
            self.assert_uses(review, target, reaches=own, ruled_out=" ".join(others))

    def test_inherited_overloads(self):
        """An inherited overload with other parameter types stays until ``new`` hides it."""
        first, second, third = [f"Shop.MakersCs.{n}.Run" for n in ("First", "Second", "Third")]
        review = self.compare_scenario("csharp/inherited_overloads", [first, second, third])
        both = ["Uses.Inherited", "Uses.Own"]
        for old, reached in ((True, (first, second)), (False, (second, third))):
            for target in (first, second, third):
                is_reached = target in reached
                with self.subTest(target=target, old=old):
                    for answer, is_expected in (
                        ("reaches", is_reached),
                        ("ruled_out", not is_reached),
                    ):
                        found = self.uses(review, target, answer, old=old)
                        self.assertEqual(found, both if is_expected else [])

    def test_type_arguments(self):
        """Methods can differ in the number of their type parameters alone."""
        find = "App.PrinterCs.Printer.Find"
        targets = [find, f"{find}#2", f"{find}#3"]
        review = self.compare_scenario("csharp/overloads", targets)
        lines = {}
        for target in targets:
            self.assert_uses(
                review, target, reaches="Uses.Types", ruled_out="Uses.Types Uses.Types"
            )
            (site,) = review.sites(target, old=False, answer="reaches")
            lines[target] = site["start"]
        self.assertLess(lines[f"{find}#2"], lines[find])
        self.assertLess(lines[find], lines[f"{find}#3"])

    def test_constructors(self):
        """``new(1)`` builds what its place wants, also in a list or behind ``with``."""
        point = "App.PointCs.Point.constructor"
        review = self.compare_scenario("csharp/constructors", [point, f"{point}#2", f"{point}#3"])
        empty = "Near.constructor#2 Plain Uses.Assigned Uses.Listed"
        sized = (
            "Near.constructor Point.constructor Uses Uses.Assigned Uses.Boxed Uses.Changed "
            "Uses.Listed Uses.Made Uses.Pairs Uses.Returned Uses.Unknown"
        )
        named = "Named.constructor Uses Uses.Assigned"
        self.assert_uses(review, point, reaches=empty, ruled_out=f"{sized} {named}")
        self.assert_uses(review, f"{point}#2", reaches=sized, ruled_out=f"{empty} {named}")
        self.assert_uses(review, f"{point}#3", reaches=named, ruled_out=f"{empty} {sized}")

    def test_headers_and_attributes(self):
        """A record and a class can have their constructor in the header, and ``[Mark]`` is one."""
        names = ["Pair", "Named", "Box", "MarkAttribute"]
        targets = [f"App.PointCs.{name}.constructor" for name in names]
        near = [f"App.PointCs.Near.constructor{number}" for number in ("", "#2")]
        review = self.compare_scenario("csharp/constructors", [*targets, *near])
        for target, own in zip(
            targets, ["Uses.Pairs", "Uses.Names", "Uses.Boxed", "Uses Uses"], strict=True
        ):
            self.assertEqual(self.uses(review, target, "reaches", old=False), own.split())
        self.assert_uses(review, near[0], ruled_out="Uses.Nears")
        self.assert_uses(review, near[1], reaches="Uses.Nears")


class Statements(JvmScenario):
    """Statements and expressions that run code without a written call."""

    def test_methods(self):
        """A variable has its type from every kind of statement, and ``#if`` hides nothing."""
        save, other = "Shop.StoreCs.Store.Save", "Shop.StoreCs.Other.Save"
        review = self.compare_scenario("csharp/statements", [save, other])
        of_store = (
            "Uses.Added Uses.Branches Uses.Compiled Uses.Inside.Local Uses.Lambdas Uses.Lambdas "
            "Uses.Later Uses.Looped Uses.Matched Uses.Named Uses.Query Uses.Text Uses.Used "
            "Uses.Waited"
        )
        self.assert_uses(review, save, reaches=of_store, ruled_out="Uses.Matched")
        self.assert_uses(review, other, reaches="Uses.Matched", ruled_out=of_store)

    def test_implicit_calls(self):
        """Properties, indexers, operators, ``using`` and ``foreach`` run methods."""
        store = "Shop.StoreCs.Store"
        targets = [f"{store}.{name}" for name in ("Size", "Size#2", "Item", "Dispose", "Open")]
        shelf = "Shop.StoreCs.Shelf.GetEnumerator"
        review = self.compare_scenario(
            "csharp/statements", [*targets, f"{store}.op_Addition", shelf, f"{store}.op_Implicit"]
        )
        getter, setter, indexer, disposer, opener = targets
        self.assert_uses(
            review,
            getter,
            reaches="Uses.Inside.Local Uses.Matched Uses.Matched Uses.Query Uses.Read Uses.Text "
            "Uses.Waited Uses.Waited Uses.Write",
            ruled_out="Uses.Read",
        )
        self.assert_uses(review, setter, reaches="Uses.Write Uses.Write", ruled_out="Uses.Write")
        self.assert_uses(review, indexer, reaches="Uses.Index")
        self.assert_uses(review, disposer, reaches="Uses.Branches Uses.Used Uses.Waited")
        self.assert_uses(review, opener, reaches="Uses.Waited Uses.Waited")
        self.assertEqual(
            self.uses(review, f"{store}.op_Addition", "reaches", old=False), ["Uses.Added"]
        )
        self.assert_uses(review, shelf, reaches="Uses.Looped")
        # Nothing at a conversion says that it runs. The method owes the language's contract.
        self.assertIn((f"{store}.op_Implicit", "convention.conversion"), review.obligations())


class Places(JvmScenario):
    """Find the type and the uses of a value by the place it stands at.

    ``Crate`` has the members of ``Store``, so a type that is mixed up shows as ``ruled_out``.
    """

    def test_switch_expressions(self):
        """``new(1)`` in an arm builds what the switch is given to, and not the method's result."""
        targets = ["Shop.StoreCs.Store.constructor#2", "Shop.StoreCs.Crate.constructor#2"]
        review = self.compare_scenario("csharp/value_places", targets)
        of_store = "Switches.Local Switches.Local Switches.Other Switches.Other Switches.Returned"
        # A class that is named as a value can be built there.
        arguments = "Mentions.Arguments Mentions.Arguments Mentions.Arguments"
        as_value = f"Mentions.Array Mentions.Checked {arguments}"
        self.assert_uses(
            review,
            targets[0],
            reaches=f"{of_store} {as_value}",
            unknown="Switches.Unclear",
            ruled_out="Shop.SwitchesCs",
        )
        self.assert_uses(
            review,
            targets[1],
            reaches="Mentions.Arguments Switches.Crates",
            unknown="Switches.Unclear",
        )

    def test_comments(self):
        """A comment before a value or between parts neither hides nor moves anything."""
        names = ["Comments.Count", "Box.Open", "Box#2.Open"]
        targets = [f"Shop.CommentsCs.{name}" for name in names]
        saves = ["Shop.StoreCs.Store.Save", "Shop.StoreCs.Crate.Save"]
        review = self.compare_scenario("csharp/value_places", [*targets, *saves])
        self.assert_uses(
            review,
            targets[0],
            reaches="Comments.Arrow Comments.Labeled Comments.Line Comments.Returned",
        )
        lines = {}
        for target in targets[1:]:
            self.assert_uses(
                review, target, reaches="Comments.Generic", ruled_out="Comments.Generic"
            )
            (site,) = review.sites(target, answer="reaches")
            lines[target] = site["line"]
        self.assertLess(lines[targets[1]], lines[targets[2]])
        crate, store = [review.sites(t, answer="reaches", path="Comments.cs") for t in saves[::-1]]
        self.assertEqual([s["line"] + 1 for s in crate], [s["line"] for s in store])

    def test_list_patterns(self):
        """A variable in ``[var first, ..]`` is an item, and one for the whole list or slice isn't.

        The items of an own class are what its indexer gives.
        """
        store, crate = "Shop.StoreCs.Store.Save", "Shop.StoreCs.Crate.Save"
        review = self.compare_scenario("csharp/value_places", [store, crate])
        of_store = ["OnList", "OnArray", "OnArray", "OnArray", "OnNested"]
        of_crate = ["OnList", "OnShelf"]
        for target, own, others in ((store, of_store, of_crate), (crate, of_crate, of_store)):
            for answer, owners in (("reaches", own), ("ruled_out", others), ("unknown", [])):
                with self.subTest(target=target, answer=answer):
                    self.assertEqual(
                        self.uses(review, target, answer, old=False, path="Patterns.cs"),
                        sorted(f"Patterns.{owner}" for owner in owners),
                    )

    def test_extension_properties(self):
        """A setter in an ``extension`` block extends the type and knows the receiver's name."""
        level = "Shop.ExtensionsCs.Extensions.Level"
        store, crate = "Shop.StoreCs.Store.Save", "Shop.StoreCs.Crate.Save"
        targets = [level, f"{level}#2", f"{level}#3", f"{level}#4", store, crate]
        review = self.compare_scenario("csharp/value_places", targets)
        self.assert_uses(review, targets[0], reaches="Levels.Read")
        self.assert_uses(review, targets[1], reaches="Levels.Write", ruled_out="Levels.WriteCrate")
        self.assert_uses(review, targets[2], ruled_out="Levels.Read")
        self.assert_uses(review, targets[3], reaches="Levels.WriteCrate", ruled_out="Levels.Write")
        of_store = ["Extensions.Level", "Extensions.Level#2"]
        of_crate = ["Extensions.Level#3", "Extensions.Level#4"]
        for target, own, others in ((store, of_store, of_crate), (crate, of_crate, of_store)):
            for answer, owners in (("reaches", own), ("ruled_out", others), ("unknown", [])):
                found = self.uses(review, target, answer, old=False, path="Extensions.cs")
                with self.subTest(target=target, answer=answer):
                    self.assertEqual(found, owners)

    def test_library_types(self):
        """Exceptions have all their base classes, and ``Take`` and ``Message`` depend on the type.

        ``Take`` of a ``BlockingCollection`` gives one item and that of a list several. On an
        unknown type it can be either. The ``Message`` of an exception is a text, and that of an
        unread library can be anything.
        """
        read, count = [f"Shop.LibraryCs.{n}Failure.Message" for n in ("Read", "Count")]
        tell = "Shop.LibraryCs.Library.Tell"
        store, crate = "Shop.StoreCs.Store.Save", "Shop.StoreCs.Crate.Save"
        targets = [read, count, tell, f"{tell}#2", f"{tell}#3", store, crate]
        review = self.compare_scenario("csharp/value_places", targets)
        on_argument = "Library.OnArgument Library.OnText"
        self.assert_uses(
            review,
            read,
            unknown="Library.Consumed Library.OnSystem",
            ruled_out=f"Library.OnArithmetic {on_argument}",
        )
        self.assert_uses(
            review,
            count,
            unknown="Library.Consumed Library.OnArithmetic Library.OnSystem",
            ruled_out=on_argument,
        )
        once, twice = "Library.OnOverloads", "Library.OnOverloads Library.OnOverloads"
        self.assert_uses(review, tell, reaches=twice, ruled_out=f"{once} Library.OnText")
        self.assert_uses(review, f"{tell}#2", reaches=once, ruled_out=f"{twice} Library.OnText")
        self.assert_uses(review, f"{tell}#3", reaches="Library.OnText", ruled_out=f"{once} {twice}")
        of_store, of_crate = ["FirstOnes", "Taken", "Taken"], ["TakenCrate"]
        for target, own, others in ((store, of_store, of_crate), (crate, of_crate, of_store)):
            for answer, owners in (
                ("reaches", own),
                ("ruled_out", others),
                ("unknown", ["Consumed", "TakenUnclear"]),
            ):
                found = self.uses(review, target, answer, old=False, path="Library.cs")
                with self.subTest(target=target, answer=answer):
                    self.assertEqual(found, [f"Library.{owner}" for owner in owners])

    def test_base_constructor(self):
        """A static constructor doesn't replace the default one, which calls the base class's."""
        review = self.compare_scenario("csharp/value_places", ["Shop.KindsCs.Base.constructor"])
        self.assert_uses(
            review,
            "Shop.KindsCs.Base.constructor",
            reaches="Derived WithBoth.constructor WithStatic Without",
        )

    def test_protected_internal(self):
        """The namespace and every subclass can name a ``protected internal`` overload.

        A ``protected`` one is no overload for a class beside it.
        """
        put = "Shop.KindsCs.Base.Put"
        review = self.compare_scenario("csharp/value_places", [put, f"{put}#2"])
        of_text = "Derived.Text Neighbour.Text"
        self.assert_uses(review, put, reaches="Neighbour.Number", ruled_out=of_text)
        self.assert_uses(review, f"{put}#2", reaches=of_text, ruled_out="Neighbour.Number")

    def test_equals_without_parameter(self):
        """An extension method ``Equals`` that has only its receiver is no ``object.Equals``."""
        equals = "Shop.SameCs.Same.Equals"
        review = self.compare_scenario("csharp/value_places", [equals])
        self.assert_uses(review, equals, reaches="Same.Differs")
        self.assertNotIn(equals, {implementation for implementation, _ in review.obligations()})

    def test_mentioned_classes(self):
        """A class counts as used in a lambda's default value and inside ``Store[]``."""
        store, crate = "Shop.StoreCs.Store", "Shop.StoreCs.Crate"
        review = self.compare_scenario("csharp/value_places", [store, crate])
        arguments = "Mentions.Arguments Mentions.Arguments Mentions.Arguments"
        for target, owners in {
            store: f"Lambdas.Defaults {arguments} Mentions.Array Mentions.Checked",
            crate: "Lambdas.Defaults Mentions.Arguments",
        }.items():
            found = self.uses(review, target, "reaches", old=False, kind="reference")
            with self.subTest(target=target):
                self.assertEqual(found, owners.split())


class Edits(JvmScenario):
    """Edits outside a caller and its callee that change what the call means.

    ``compare`` checks that an overlay, a refresh and a fresh start agree.
    """

    def edit(self, scenario, path, before, after, targets, **options):
        """Replace one text in a scenario.

        Args:
            scenario: Directory below ``test-scenarios``.
            path: File to change.
            before: Text that occurs once.
            after: Its replacement.
            targets: Qualified names to query.
            options: Further arguments of ``compare``.

        Returns:
            The review.
        """
        base = {
            name.removeprefix("before/"): text
            for name, text in load_scenario(scenario).items()
            if name.startswith("before/")
        }
        self.assertEqual(base[path].count(before), 1, before)
        changed = base[path].replace(before, after)
        return self.compare(base, {path: changed}, targets, **options)

    def test_override(self):
        """Without ``override`` the subclass has a method of its own."""
        ring, circle = "Shapes.DiscCs.Ring.Draw", "Shapes.CircleCs.Circle.Draw"
        review = self.edit(
            "csharp/members", "Shapes/Disc.cs", "override int Draw", "new int Draw", [ring, circle]
        )
        self.assertIn("Uses.OnField", self.uses(review, ring, "covered", old=True))
        self.assertIn("Uses.OnField", self.uses(review, ring, "ruled_out", old=False))
        self.assertIn("Uses.OnRing", self.uses(review, ring, "reaches", old=False))

    def test_global_using(self):
        """A ``global using`` in one file changes what a name means in another one."""
        shared, own = "Shared.ClockCs.Clock.Now", "Shop.RulesCs.Tools.Clock.Now"
        review = self.edit(
            "csharp/names",
            "Usings.cs",
            "global using Shared;",
            "global using Shop.Tools;",
            [shared, own],
        )
        self.assertEqual(self.uses(review, shared, "reaches", old=True), ["App.Shared"])
        self.assertEqual(self.uses(review, shared, "reaches", old=False), [])
        self.assertIn("App.Shared", self.uses(review, own, "reaches", old=False))

    def test_static_using(self):
        """A file no longer opens the class with an extension method."""
        target = "Hidden.ExtensionsCs.Others.Show"
        review = self.edit(
            "csharp/extensions",
            "App/Static.cs",
            "using static Hidden.Others;",
            "using Hidden.Inner;",
            [target],
        )
        self.assertIn("Alone.OnMoney", self.uses(review, target, "reaches", old=True))
        self.assertNotIn("Alone.OnMoney", self.uses(review, target, "reaches", old=False))

    def test_base_class_of_another_part(self):
        """One part of a class loses the base class that the members of another part use."""
        audit = "Shop.BaseCs.Base.Audit"
        review = self.edit(
            "csharp/parts", "Shop/Store.cs", "class Store : Base", "class Store", [audit]
        )
        self.assertIn("Store.Load", self.uses(review, audit, "reaches", old=True))
        self.assertNotIn("Store.Load", self.uses(review, audit, "reaches", old=False))

    def test_visibility(self):
        """An overload that becomes public takes the call away from another one."""
        name = "App.PrinterCs.Printer.Print"
        review = self.edit(
            "csharp/overloads",
            "Printer.cs",
            "private int Print(char sign)",
            "public int Print(char sign)",
            [f"{name}#2", f"{name}#10"],
        )
        self.assertIn("Uses.Sign", self.uses(review, f"{name}#2", "reaches", old=True))
        self.assertIn("Uses.Sign", self.uses(review, f"{name}#2", "ruled_out", old=False))
        self.assertIn("Uses.Sign", self.uses(review, f"{name}#10", "reaches", old=False))

    def test_type_parameters(self):
        """A method gets more type parameters, and a call that writes one no longer means it."""
        find = "App.PrinterCs.Printer.Find"
        review = self.edit(
            "csharp/overloads", "Printer.cs", "Find<T>(", "Find<T, TMore, TLast>(", [find]
        )
        self.assertEqual(self.uses(review, find, "reaches", old=True), ["Uses.Types"])
        self.assertEqual(self.uses(review, find, "ruled_out", old=False), ["Uses.Types"] * 3)

    def test_error_and_repair(self):
        """A file with a syntax error is a coverage gap, and its words are possible uses."""
        circle, path = "Shapes.CircleCs.Circle.Draw", "Uses.cs"
        review = self.edit(
            "csharp/members", path, "int OnContract()", "int OnContract(", [circle], gaps=[path]
        )
        calls = self.uses(review, circle, "reaches", old=True, kind="call")
        self.assertEqual(calls.count("Uses.OnField"), 2)
        unread = review.sites(circle, old=False, answer="unknown")
        self.assertEqual({(s["path"], s["kind"]) for s in unread}, {(path, "text")})


class Texts(JvmScenario):
    """Files as they come: documentation, characters, line ends and other languages."""

    def test_documentation_and_offsets(self):
        """Documentation belongs to its unit, and offsets are those of the bytes.

        The byte order mark that many C# files start with is not counted.
        """
        source = (
            "\ufeffnamespace App;\r\n"
            "/// <summary>Ünit.</summary>\r\n"
            "class Ä {\r\n"
            "    /// Saves *é*.\r\n"
            "    /// Twice.\r\n"
            "    static int Save() { return 1; }\r\n"
            "    /* é */ int Run() { return Save(); }\r\n"
            "}\r\n"
        )
        save = "App.ACs.Ä.Save"
        changed = source.replace("return 1", "return 2")
        review = self.compare({"A.cs": source}, {"A.cs": changed}, [save], outline=["A.cs"])
        (site,) = review.sites(save, old=False)
        self.assertEqual(source[1:].encode()[site["start"] : site["end"]], b"Save()")
        self.assertEqual(site["line"], 7)
        docs = {u["name"]: u["doc"] for u in review.outlines["A.cs"]["units"]}
        self.assertEqual(docs["Ä.Save"], "Saves *é*.\nTwice.")
        self.assertIn("Ünit.", docs["Ä"])

    def test_branches_that_cannot_be_read(self):
        """The words of a branch that cuts through a declaration are possible uses."""
        source = (
            "class A {\n"
            "    static int Save() { return 1; }\n"
            "#if X\n    void Run(int a)\n#else\n    void Run(int b = Save())\n#endif\n"
            "    { Save(); }\n}\n"
        )
        changed = source.replace("return 1", "return 2")
        review = self.compare({"A.cs": source}, {"A.cs": changed}, ["ACs.A.Save"])
        sites = {(s["line"], s["answer"]) for s in review.sites("ACs.A.Save", old=False)}
        self.assertEqual(sites, {(8, "reaches"), (6, "unknown")})

    def test_unread_languages(self):
        """A Razor page can call the code of the project, and codalu doesn't read it."""
        source = "public class A { public static int Save() { return 1; } }\n"
        page = "@A.Save()\n"
        review = self.compare(
            {"A.cs": source, "Page.razor": page},
            {"A.cs": source.replace("return 1", "return 2")},
            ["ACs.A.Save"],
            gaps=["Page.razor"],
        )
        self.assertEqual({u["id"] for u in review.diff["units"]}, {"ACs.A.Save"})
