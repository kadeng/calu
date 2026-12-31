"""Java projects for comparing two snapshots, without a build tool or a Java compiler.

Each test compares four local ``codalu`` workers on a scenario of ``test-scenarios/java`` or
``test-scenarios/cross-language``, or on files written in the test, and never compiles or runs
them. ``save`` of the class ``Store`` in ``Store.java`` of the package ``shop`` is
``shop.StoreJava.Store.save``.

The expected callers were compared with those that ``javac`` gives for the same files when the
tests were written. The scenarios name a few classes that don't exist (``Missing``,
``Canvas``), for values of unknown type.
"""

from jvm import JvmScenario
from scenario import load_scenario


class Members(JvmScenario):
    """Decide a method by the type it is called on."""

    def test_dispatch(self):
        """A call through an interface is covered by its contract.

        A call on the class or on a subclass that doesn't override the method reaches it. An
        unrelated class with the same method and another implementation are ruled out. A library
        type can't be a project class that no one derives from.
        """
        circle, shape = "shapes.CircleJava.Circle.draw", "shapes.ShapeJava.Shape.draw"
        label = "shapes.LabelJava.Label.draw"
        anonymous = "uses.UsesJava.Uses.<local@SHARED>.new-Shape.draw"
        review = self.compare_scenario("java/members", [circle, shape, label, anonymous])
        self.assertEqual({u["id"] for u in review.diff["units"]}, {circle})
        on_circle = (
            "Disc.both Uses.onChecked Uses.onChecked Uses.onClass Uses.onField Uses.onField "
            "Uses.onItems Uses.onItems Uses.onItems Uses.onSubclass"
        )
        on_shape = "Shape.twice Shape.twice Uses.onBounded Uses.onContract Uses.onItems"
        others = "Uses.onChecked Uses.onChecked Uses.onOther Uses.onOther Uses.withColor"
        self.assert_uses(
            review,
            circle,
            reaches=on_circle,
            covered=on_shape,
            unknown="Uses.onLibrary",
            ruled_out=others,
        )
        self.assert_uses(
            review,
            shape,
            reaches=on_shape,
            unknown="Uses.onLibrary",
            ruled_out=f"{on_circle} {others}",
        )
        self.assert_uses(
            review,
            label,
            reaches="Uses.onChecked Uses.onOther",
            ruled_out=f"{on_circle} {on_shape} Uses.onLibrary Uses.onChecked Uses.onOther "
            "Uses.withColor",
        )
        self.assert_uses(
            review,
            anonymous,
            covered=on_shape,
            ruled_out=f"{on_circle} {others} Uses.onLibrary",
        )

    def test_what_no_subclass_overrides(self):
        """Private and static methods of the same name in a subclass are other methods."""
        base, sub = "shapes.CircleJava.Circle", "shapes.DiscJava.Disc"
        targets = [f"{base}.reset", f"{sub}.reset", f"{base}.create", f"{sub}.create"]
        review = self.compare_scenario("java/members", targets)
        self.assert_uses(review, targets[0], reaches="Circle.draw", ruled_out="Disc.both")
        self.assert_uses(review, targets[1], reaches="Disc.both", ruled_out="Circle.draw")
        self.assert_uses(review, targets[2], reaches="Uses Uses.made", ruled_out="Uses.madeDisc")
        self.assert_uses(review, targets[3], reaches="Uses.madeDisc", ruled_out="Uses Uses.made")
        owed = {declaration for _, declaration in review.obligations()}
        self.assertEqual(owed, {"shapes.ShapeJava.Shape.draw", "convention.compareTo"})


class Names(JvmScenario):
    """Look up a name through classes, imports and packages."""

    def test_names(self):
        """A bare call means the nearest class that has a method of the name.

        A variable or field of the name is never called, an import comes after the classes
        around the call, and the arguments play no part.
        """
        own, imported = "base.BaseJava.Base.save", "tools.ToolsJava.Tools.save"
        review = self.compare_scenario("java/names", [own, imported])
        members = (
            "App.Inner.ofTheObjectAround App.Inner.ofTheObjectAround App.byThis App.byThis "
            "App.Nested.throughTheClassAround App.inherited"
        )
        imports = "App.qualified Star.opened"
        self.assert_uses(review, own, reaches=members, ruled_out=imports)
        self.assert_uses(review, imported, reaches=imports, ruled_out=members)

    def test_static_members_and_nested_classes(self):
        """Static methods, imported constants and nested classes of an interface are found."""
        store, check = "base.BaseJava.Base.store", "tools.ToolsJava.Tools.check"
        private, setting = "app.StarJava.Star.check", "base.DefaultsJava.Defaults.Setting"
        targets = [store, check, private, setting, f"{setting}.run"]
        review = self.compare_scenario("java/names", targets)
        self.assert_uses(
            review,
            store,
            reaches="App.Nested.throughTheClassAround App.ofTheClass App.ofTheClass App.ofTheClass",
        )
        in_app = "App.Inner.later App.Inner.ofTheObjectAround App.imported"
        self.assert_uses(review, check, reaches=in_app, ruled_out="Star.own")
        self.assert_uses(review, private, reaches="Star.own", ruled_out=in_app)
        self.assert_uses(review, setting, reaches="App.nestedClasses Tools")
        self.assert_uses(
            review,
            f"{setting}.run",
            reaches="App.imported App.nestedClasses Star.opened",
            ruled_out="App.Inner.later",
        )


class Calls(JvmScenario):
    """Match calls with methods and constructors."""

    def test_overloads(self):
        """The types of the arguments tell overloads apart, if they are known for certain.

        ``print(1)`` means ``print(int)`` and not ``print(long)``, and a method for any number
        of arguments comes last. A call with a value of unknown type can mean each of them, and
        so can one with a value of which only an upper bound is known. Classes of the project
        with the names ``Any``, ``Class`` and ``Array`` are not mistaken for those of the library.
        """
        name = "app.PrinterJava.Printer.print"
        text, number, big, thing, row, values, small = [
            name,
            *(f"{name}#{i}" for i in range(2, 8)),
        ]
        special = "app.SpecialJava.Special.print"
        uses = {
            text: ["Uses.text"] * 4,
            number: ["Uses.number"],
            big: ["Uses.big"],
            thing: ["Uses.thing"] * 4,
            row: ["Uses.row"],
            values: ["Uses.values"] * 2,
            small: ["Uses.small"],
        }
        review = self.compare_scenario("java/overloads", [*uses, special])
        # `names.size()` is an `int`, and for the table of library methods perhaps a `long`.
        size = ["Uses.number"]
        everywhere = ["Uses.bounded", "Uses.unclear"]
        every = [use for own in uses.values() for use in own] + size
        for target, own in uses.items():
            reached = own + (size if target in (number, big, thing, small) else [])
            others = list(every)
            for use in reached:
                others.remove(use)
            self.assert_uses(
                review, target, reaches=" ".join(reached + everywhere), ruled_out=" ".join(others)
            )
        self.assertEqual(
            self.uses(review, special, "covered"), sorted(["Uses.number", *size, *everywhere])
        )

    def test_overloads_by_operators(self):
        """An operator gives the type that Java's numeric promotion makes of its operands.

        ``a & 0xFFL`` is a ``long`` and ``-c`` of a character an ``int``. Where only one operand
        is wide, both types stay possible. Arithmetic with ``float`` fits a ``Float``.
        """
        name = "app.PrinterJava.Printer"
        number, big, sign, answer = [f"{name}.print{i}" for i in ("", "#2", "#3", "#4")]
        real, text = f"{name}.show", f"{name}.show#2"
        review = self.compare_scenario("java/number_types", [number, big, sign, answer, real, text])
        wide, narrow = ["Uses.wide"], ["Uses.narrow"] * 4
        signed, answers, unread = ["Uses.signed"] * 2, ["Uses.answers"], ["Uses.unread"]
        uses = {
            number: [*wide * 2, *narrow],
            big: [*wide * 3, *signed],
            sign: [],
            answer: answers,
        }
        every = [*wide * 3, *narrow, *signed, *answers]
        for target, own in uses.items():
            others = list(every)
            for use in own:
                others.remove(use)
            self.assert_uses(
                review, target, reaches=" ".join(own + unread), ruled_out=" ".join(others)
            )
        floats, texts = "Uses.floats Uses.floats", "Uses.texts"
        self.assert_uses(review, real, reaches=floats, ruled_out=texts)
        self.assert_uses(review, text, reaches=texts, ruled_out=floats)

    def test_peek(self):
        """``peek`` of a queue, deque or stack gives an item, that of a stream the stream."""
        save = "app.StoreJava.Store.save"
        review = self.compare_scenario("java/peek", [save])
        self.assert_uses(
            review,
            save,
            reaches="Uses.queue Uses.deque Uses.others Uses.others " + "Uses.stream " * 3,
        )

    def test_inherited_overloads(self):
        """An inherited overload with other parameter types stays beside the nearer one.

        Only the numbers of the arguments are compared where a call's result is typed, so each
        call on ``Counting`` can give the result of both. The edit overrides the inherited one.
        A method that fills in a type parameter overrides the one of the interface.
        """
        first, second, third = [f"shop.RowsJava.{n}.run" for n in ("First", "Second", "Third")]
        filled = "shop.MakersJava.Second2.run"
        review = self.compare_scenario("java/inherited_overloads", [first, second, third, filled])
        both, above, generic = ["Uses.inherited", "Uses.own"], ["Uses.above"], ["Uses.filledIn"]
        for old, target, reaches in (
            (True, first, [*above, *both]),
            (True, second, both),
            (True, third, []),
            (True, filled, generic),
            (False, first, above),
            (False, second, both),
            (False, third, both),
            (False, filled, generic),
        ):
            with self.subTest(target=target, old=old, kind="call"):
                self.assertEqual(
                    self.uses(review, target, "reaches", old=old, kind="call"), reaches
                )
                covered = {True: [*above, *both], False: above}[old] if target == filled else []
                self.assertEqual(
                    self.uses(review, target, "covered", old=old, kind="call"), covered
                )
                self.assertEqual(self.uses(review, target, "unknown", old=old, kind="call"), [])

    def test_lambdas(self):
        """A lambda's parameters get their types from the interface it stands for.

        That can be one of the project or of the library, and the call can be one of a stream.
        """
        save, following = "app.StoreJava.Store.save", "app.StoreJava.Store.next"
        review = self.compare_scenario("java/lambdas", [save, following])
        self.assert_uses(
            review,
            save,
            reaches="Uses Uses.ownInterface Uses.ownInterface Uses.returned Uses.results "
            + "Uses.libraryInterface " * 4
            + "Uses.streams " * 5
            + "Uses.references " * 3,
            unknown="Uses.unclear",
        )
        self.assert_uses(review, following, reaches="Uses.results Uses.streams")

    def test_constructors(self):
        """A constructor runs for ``new``, ``this(1)``, ``super(1)`` and without being named."""
        base = "app.BaseJava.Base"
        review = self.compare_scenario(
            "java/constructors", [f"{base}.constructor", f"{base}.constructor#2", base]
        )
        empty = "Implicit.constructor Silent Uses"
        sized = "Base.constructor Explicit.constructor Uses.anonymous Uses.second"
        self.assert_uses(
            review, f"{base}.constructor", reaches=f"{empty} Uses.reference", ruled_out=sized
        )
        self.assert_uses(
            review, f"{base}.constructor#2", reaches=f"{sized} Uses.reference", ruled_out=empty
        )
        self.assertEqual(
            self.uses(review, base, "reaches"),
            sorted(
                f"{empty} Explicit.constructor Uses.anonymous Uses.second Uses.reference".split()
            ),
        )

    def test_super(self):
        """A call through ``super`` runs the base class's method, also inside a longer call.

        An overload can come from a class above the nearest one that has the name.
        """
        source = (
            "package app;\n"
            "class Top { Top save(int id) { return this; } Top run() { return this; } }\n"
            "class Middle extends Top { Top save(String name) { return this; } }\n"
            "class Low extends Middle {\n"
            "    @Override Top save(int id) { return super.save(id).run(); }\n"
            "    @Override Top save(String name) { return super.save(name); }\n"
            "}\n"
        )
        top, middle, low = [f"app.AJava.{name}.save" for name in ("Top", "Middle", "Low")]
        changed = source.replace("Top run() { return this; }", "Top run() { return null; }")
        review = self.compare({"A.java": source}, {"A.java": changed}, [top, middle, low])
        self.assertEqual(self.uses(review, top, "reaches", old=False), ["Low.save"])
        self.assertEqual(self.uses(review, middle, "reaches", old=False), ["Low.save#2"])
        self.assertEqual(self.uses(review, low, "reaches", old=False), [])

    def test_records_and_enums(self):
        """The header of a record is a constructor and makes the accessors.

        A written accessor is a method. A label of a ``switch`` names a constant.
        """
        point, level = "app.PointJava.Point", "app.LevelJava.Level"
        targets = [f"{point}.constructor", f"{point}.constructor#2", f"{point}.y"]
        targets += [f"{level}.constructor", f"{level}.LOW", f"{level}.LOW.title", f"{level}.next"]
        review = self.compare_scenario("java/constructors", targets)
        header, compact, written, constructor, low, title, following = targets
        self.assert_uses(
            review,
            header,
            reaches="Uses.accessors Uses.parts Uses.point",
            covered="Uses.accessors",
        )
        self.assert_uses(review, compact, reaches="Uses.parts Uses.point")
        self.assert_uses(review, written, reaches="Uses.accessors")
        self.assert_uses(review, constructor, reaches="Level.HIGH Level.LOW")
        self.assert_uses(review, low, reaches="Uses.level Uses.name")
        self.assert_uses(review, title, covered="Uses.name")
        self.assert_uses(review, following, reaches="Uses.level Uses.name")

    def test_statements(self):
        """Resources are closed, and a variable has its type only where it is visible."""
        door = "app.DoorJava.Door"
        targets = [f"{door}.knock", "app.UsesJava.Other.knock", f"{door}.close"]
        targets += [f"{door}.Trouble.explain", f"{door}.Surprise.explain"]
        review = self.compare_scenario("java/statements", targets)
        of_door = (
            "Uses.branches Uses.branches Uses.branches Uses.branches Uses.caught Uses.caught "
            "Uses.fieldThenVariable Uses.given Uses.resource Uses.resource"
        )
        of_other = "Uses.branches Uses.branches Uses.fieldThenVariable"
        self.assert_uses(review, targets[0], reaches=of_door, ruled_out=of_other)
        self.assert_uses(review, targets[1], reaches=of_other, ruled_out=of_door)
        self.assert_uses(review, targets[2], reaches="Uses.given Uses.resource Uses.resource")
        self.assert_uses(review, targets[3], reaches="Uses.caught")
        self.assert_uses(review, targets[4], ruled_out="Uses.caught")

    def test_annotations(self):
        """An annotation uses its type and each element it sets."""
        mark = "app.UsesJava.Uses.Mark"
        review = self.compare_scenario("java/statements", [mark, f"{mark}.value", f"{mark}.times"])
        self.assert_uses(review, mark, reaches="Uses.marked Uses.markedTwice")
        self.assert_uses(review, f"{mark}.value", reaches="Uses.marked Uses.markedTwice")
        self.assert_uses(review, f"{mark}.times", reaches="Uses.markedTwice")


class WithKotlin(JvmScenario):
    """Java and Kotlin files that use each other."""

    SCENARIO = "cross-language/java_and_kotlin"

    def test_kotlin_uses_java(self):
        """Kotlin reads and writes the accessors of a Java class like a property."""
        store = "shop.StoreJava.Store"
        names = ["save", "getTitle", "setTitle", "open", "lend"]
        save, getter, setter, opened, lend = [f"{store}.{name}" for name in names]
        review = self.compare_scenario(self.SCENARIO, [save, getter, setter, opened, lend])
        self.assert_uses(review, save, reaches="lent members opened")
        self.assert_uses(review, getter, reaches="accessors members", ruled_out="unrelated")
        self.assert_uses(review, setter, reaches="members")
        self.assert_uses(review, opened, reaches="opened")
        self.assert_uses(review, lend, reaches="lent")

    def test_java_uses_kotlin(self):
        """Java calls accessors for a property and the class of a file for its functions."""
        shelf = "shop.ShelfKt.Shelf"
        members = [f"{shelf}.{name}" for name in ("constructor", "label", "fill")]
        build, count, describe = f"{shelf}.Companion.build", "shop.ShelfKt.count", "describe"
        describe = f"shop.ShelfKt.{describe}"
        override = "uses.FromJavaJava.FromJava.fill"
        review = self.compare_scenario(self.SCENARIO, [*members, build, count, describe, override])
        self.assert_uses(review, members[0], reaches="FromJava.constructor Shelf.Companion.build")
        self.assert_uses(review, members[1], reaches="FromJava.members FromJava.members describe")
        self.assert_uses(review, members[2], reaches="FromJava.members")
        self.assert_uses(review, build, reaches="FromJava.built FromJava.companion")
        self.assert_uses(review, count, reaches="FromJava.ofTheFile FromJava.ofTheFile")
        self.assert_uses(review, describe, reaches="FromJava.extension")
        self.assert_uses(review, override, covered="FromJava.members")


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

    def test_base_class(self):
        """A class loses its interface, and calls through the interface no longer run it."""
        cube = "shapes.CubeJava.Cube.draw"
        review = self.edit(
            "java/members", "shapes/Cube.java", "class Cube implements Shape", "class Cube", [cube]
        )
        self.assertIn("Uses.onContract", self.uses(review, cube, "covered", old=True))
        self.assertIn("Uses.onContract", self.uses(review, cube, "ruled_out", old=False))

    def test_a_method_becomes_private(self):
        """A call on the base class still reaches its method when a subclass adds an override.

        A second edit makes a method of a base class private. Calls that name the imported method
        of the same name, or that stand in another class, keep reaching it. By Java's rules
        the bare calls in ``App`` mean the imported one after the edit too. Codalu doesn't know
        that (README, limits for Java) and still takes the private one.
        """
        target = "shapes.CircleJava.Circle.draw#2"
        review = self.edit(
            "java/members",
            "shapes/Disc.java",
            "    private int reset() {",
            "    public int draw(int scale, String color) {\n        return 5;\n    }\n\n"
            "    private int reset() {",
            [target, "shapes.DiscJava.Disc.draw"],
        )
        self.assertEqual(self.uses(review, target, "reaches", old=False), ["Uses.withColor"])
        review = self.edit(
            "java/names",
            "base/Base.java",
            "protected int save(String name)",
            "private int save(String name)",
            ["tools.ToolsJava.Tools.save"],
        )
        for old in (True, False):
            self.assertEqual(
                self.uses(review, "tools.ToolsJava.Tools.save", "reaches", old=old),
                ["App.qualified", "Star.opened"],
            )
            self.assertIn(
                "App.inherited",
                self.uses(review, "tools.ToolsJava.Tools.save", "ruled_out", old=old),
            )

    def test_static_import(self):
        """A changed import makes an unchanged call mean another method.

        The other one takes a number, so the call of a text fits neither.
        """
        check, other = "tools.ToolsJava.Tools.check", "app.StarJava.Star.check"
        review = self.edit(
            "java/names",
            "app/App.java",
            "import static tools.Tools.check;",
            "import static app.Star.check;",
            [check, other],
        )
        self.assertIn("App.imported", self.uses(review, check, "reaches", old=True))
        self.assertIn("App.imported", self.uses(review, check, "ruled_out", old=False))
        self.assertEqual(self.uses(review, check, "reaches", old=False), [])
        self.assertIn("App.imported", self.uses(review, other, "ruled_out", old=False))

    def test_overload(self):
        """A new overload takes the call away from another one."""
        name = "app.PrinterJava.Printer.print"
        review = self.edit(
            "java/overloads",
            "app/Printer.java",
            "    /** Prints a row. */",
            "    /** Prints a list. */\n    int print(java.util.List<String> names) {\n"
            "        return 9;\n    }\n\n    /** Prints a row. */",
            [f"{name}#4"],
        )
        self.assertEqual(self.uses(review, f"{name}#4", "reaches", old=True).count("Uses.thing"), 4)
        self.assertEqual(
            self.uses(review, f"{name}#4", "reaches", old=False).count("Uses.thing"), 3
        )

    def test_record_component(self):
        """A removed accessor method leaves the one that the header makes."""
        header = "app.PointJava.Point.constructor"
        review = self.edit(
            "java/constructors",
            "app/Point.java",
            "    public int y() {\n        return y;\n    }\n",
            "",
            [header],
        )
        self.assertEqual(self.uses(review, header, "reaches", old=True).count("Uses.accessors"), 1)
        self.assertEqual(self.uses(review, header, "reaches", old=False).count("Uses.accessors"), 2)

    def test_error_and_repair(self):
        """A file with a syntax error is a coverage gap, and its words are possible uses."""
        circle, path = "shapes.CircleJava.Circle.draw", "uses/Uses.java"
        review = self.edit(
            "java/members", path, "int onField() {", "int onField( {", [circle], gaps=[path]
        )
        self.assertEqual(self.uses(review, circle, "reaches", old=True).count("Uses.onField"), 2)
        self.assertEqual(self.uses(review, circle, "covered", old=False), ["Shape.twice"] * 2)
        unread = review.sites(circle, old=False, answer="unknown")
        self.assertEqual({(s["path"], s["kind"]) for s in unread}, {(path, "text")})


class Texts(JvmScenario):
    """Files as they come: documentation, characters and line ends."""

    def test_documentation_and_offsets(self):
        """Documentation belongs to its unit, and offsets are those of the bytes."""
        source = (
            "package app;\r\n"
            "/** Ünit. */\r\n"
            "class Ä {\r\n"
            "    /// Saves *é*.\r\n"
            "    /// Twice.\r\n"
            "    // Not part of it.\r\n"
            "    static int save() { return 1; }\r\n"
            "    /* é */ int run() { return save(); }\r\n"
            "}\r\n"
        )
        save = "app.AJava.Ä.save"
        changed = source.replace("return 1", "return 2")
        review = self.compare({"A.java": source}, {"A.java": changed}, [save], outline=["A.java"])
        (site,) = review.sites(save, old=False)
        self.assertEqual(source.encode()[site["start"] : site["end"]], b"save()")
        self.assertEqual(site["line"], 8)
        docs = {u["name"]: u["doc"] for u in review.outlines["A.java"]["units"]}
        self.assertEqual(docs, {"": "", "Ä": "Ünit.", "Ä.save": "Saves *é*.\nTwice.", "Ä.run": ""})
