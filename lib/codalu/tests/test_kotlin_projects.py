"""Kotlin projects for comparing two snapshots, without Gradle or a Kotlin compiler.

Most tests compare four local ``codalu`` workers on a scenario of
``test-scenarios/kotlin`` or on files written in the test. Some checks ask a single
worker. No test compiles or runs the files. A unit is named after its package, its file
and its place in the file: ``save`` in ``Store.kt`` of the package ``shop.store`` is
``shop.store.StoreKt.save``.

The expected callers of the scenarios that a compiler accepts were compared with the
Kotlin compiler's own resolution when they were written.
"""

from collections import Counter

from jvm import JvmScenario
from scenario import BINARY, Worker, load_scenario


class Names(JvmScenario):
    """Look up a name through scopes, packages and imports."""

    def test_packages(self):
        """Files of a package share its names, wherever they lie.

        A private function is another one in each file, a function of the same name in
        another package is not meant, and the number of arguments tells overloads apart.
        """
        save = "shop.store.StoreKt.save"
        remote = "shop.remote.RemoteKt.save"
        checks = ["shop.store.StoreKt.check", "shop.store.JobsKt.check"]
        review = self.compare_scenario("kotlin/packages", [save, f"{save}#2", remote, *checks])
        self.assertEqual({u["id"] for u in review.diff["units"]}, {save})
        self.assert_uses(
            review,
            save,
            reaches="nightly checkedSave byName qualified renamed star shop.app.RenamedKt",
            ruled_out="notVisible other twoNumbers",
        )
        self.assertEqual(self.uses(review, save, "reaches", kind="import"), ["shop.app.RenamedKt"])
        self.assert_uses(
            review,
            f"{save}#2",
            reaches="twoNumbers shop.app.RenamedKt",
            ruled_out="nightly checkedSave byName qualified renamed star notVisible other",
        )
        self.assert_uses(
            review,
            remote,
            reaches="other",
            ruled_out="nightly checkedSave byName qualified star notVisible twoNumbers "
            "shop.app.RenamedKt",
        )
        self.assert_uses(review, checks[0], reaches="checkedSave", ruled_out="checked")
        self.assert_uses(review, checks[1], reaches="checked", ruled_out="checkedSave")

    def test_an_opened_package_is_exchanged(self):
        """A changed ``import p.*`` makes an unchanged function call another one."""
        local, remote = "local.LocalKt.save", "remote.RemoteKt.save"
        review = self.compare_scenario("kotlin/star_import_moves", [local, remote])
        self.assertIn(
            {"name": "app.AppKt.save", "old": local, "new": remote}, review.diff["bindings"]
        )
        self.assertLessEqual({local, remote}, set(review.diff["candidates"]))
        self.assertEqual(review.answers(local, old=True), {"app.AppKt.run": "reaches"})
        self.assertEqual(review.answers(local), {"app.AppKt.run": "ruled_out"})
        self.assertEqual(review.answers(remote, old=True), {"app.AppKt.run": "ruled_out"})
        self.assertEqual(review.answers(remote), {"app.AppKt.run": "reaches"})

    def test_implicit_receivers(self):
        """A bare name is a member of the object around it before it is a top-level function.

        The object is the class, the receiver of an extension function or that of a function
        literal, and not the outer class of a class without ``inner``. A local name comes
        before all of them.
        """
        method, function = "app.base.BaseKt.Base.flush", "app.base.BaseKt.flush"
        reset = "app.base.BaseKt.Base.Companion.reset"
        review = self.compare_scenario("kotlin/implicit_receivers", [method, function, reset])
        members = (
            "Sub.inherited Sub.withThis Sub.Inner.ofTheOuterInstance Sub.Inner.byLabel "
            "applied ownBuilder extended"
        )
        functions = "Sub.Nested.hasNoOuterInstance onNothing plainLiteral"
        neither = "Unrelated.own withAnother parameter localFunction literalParameter"
        self.assert_uses(review, method, reaches=members, ruled_out=f"{functions} {neither}")
        self.assert_uses(review, function, reaches=functions, ruled_out=f"{members} {neither}")
        self.assert_uses(review, reset, reaches="Sub.ofTheBaseClass")

    def test_a_variable_named_like_its_function(self):
        """``val token = token()`` calls the function.

        Only after it the variable is meant, and a call through a variable that is no function
        still means the function.
        """
        source = (
            "package app\n"
            "fun token() = 1\n"
            "val state = 2\n"
            "fun run(): Int {\n"
            "    val token = token()\n"
            "    val state = state + token\n"
            "    return state + token()\n"
            "}\n"
        )
        targets = ["app.AppKt.token", "app.AppKt.state"]
        review = self.compare({"App.kt": source}, {"App.kt": source.replace("= 1", "= 3")}, targets)
        rows = {t: [(s["line"], s["answer"]) for s in review.sites(t)] for t in targets}
        self.assertEqual(rows[targets[0]], [(5, "reaches"), (7, "reaches")])
        self.assertEqual(rows[targets[1]], [(6, "reaches"), (7, "ruled_out")])

    def test_files_with_the_same_name(self):
        """One file name in several directories gives several modules.

        A call of a function with one implementation per platform can run each of them.
        """
        targets = [f"app.PlatformKt@{name}.platform" for name in ("common", "jvm", "native")]
        review = self.compare_scenario("kotlin/same_file_names", targets)
        self.assertEqual([u["id"] for u in review.diff["units"]], [targets[1]])
        for target in targets:
            self.assert_uses(review, target, reaches="app.PlatformKt@common.greeting")

    def test_scripts(self):
        """The top-level names of a ``.kts`` file are its own.

        Its statements belong to the module.
        """
        targets = ["build_gradleKts.names", "build_gradleKts@tools.names"]
        review = self.compare_scenario("kotlin/scripts", targets)
        self.assert_uses(
            review,
            targets[0],
            reaches="build_gradleKts build_gradleKts.version",
            ruled_out="build_gradleKts@tools",
        )

    def test_projects(self):
        """A file sees the packages of the projects that its own one depends on, and no others.

        The halves of a package in two projects belong together.
        """
        projects = [
            {"name": "shared", "root": "shared"},
            {"name": "app", "root": "app", "depends_on": ["shared"]},
            {"name": "alone", "root": "alone"},
        ]
        send, close = "shared::api.ApiKt.send", "shared::api.ApiKt.Client.close"
        review = self.compare_scenario(
            "kotlin/two_projects", [send, close], settings={"projects": projects}
        )
        self.assert_uses(review, send, reaches="local main", ruled_out="main")
        self.assert_uses(review, close, reaches="main")
        (outside,) = review.sites(send, answer="ruled_out")
        self.assertEqual(outside["owner"], "alone::app.MainKt.main")

    def test_beside_other_languages(self):
        """A Python, a TypeScript and a Kotlin function of one name have their own callers."""
        files = {
            "tool.py": "def save(text):\n    return text\n\n\ndef run():\n    return save(1)\n",
            "web.ts": "export function save(x: string) { return x }\nexport const a = save('a')\n",
            "Tool.kt": 'fun save(text: String) = text\nfun run() = save("a")\n',
        }
        targets = ["tool.save", "web.save", "ToolKt.save"]
        review = self.compare(
            files, {"Tool.kt": files["Tool.kt"].replace("= text", '= text + "!"')}, targets
        )
        for target, caller in zip(targets, ("tool.run", "web", "ToolKt.run"), strict=True):
            expected = dict.fromkeys(("tool.run", "web", "ToolKt.run"), "ruled_out")
            self.assertEqual(review.answers(target), expected | {caller: "reaches"})

    def test_a_constructor_is_not_run_through_a_value_of_another_language(self):
        """``kind()`` in Python and ``super()`` in TypeScript build no Kotlin class.

        Neither names it. A use of the name itself is still listed, as for any other unit.
        """
        kotlin = 'class Store(val name: String)\n\nfun make() = Store("a")\n'
        files = {
            "Store.kt": kotlin,
            "tool.py": "def make(kind):\n    return kind()\n",
            "web.ts": "class A {}\nexport class B extends A { constructor() { super() } }\n",
            "named.py": "def make(Store):\n    return Store()\n",
        }
        review = self.compare(
            files,
            {"Store.kt": kotlin.replace("name", "title")},
            ["StoreKt.Store.constructor"],
        )
        self.assertEqual(
            review.answers("StoreKt.Store.constructor"),
            {"StoreKt.make": "reaches", "named.make": "unknown"},
        )

    def test_beside_groovy(self):
        """A Groovy file can call the function, and Codalu does not read it.

        So it is a coverage gap, and a client searches it in its own way. In a project without
        Kotlin code the same file is none, also when the Kotlin file goes away in an overlay.
        """
        groovy = "app/Main.groovy"
        review = self.compare_scenario("kotlin/beside_groovy", ["shop.StoreKt.save"], gaps=[groovy])
        self.assert_uses(review, "shop.StoreKt.save", reaches="both both")
        root = str(self.root)
        with Worker(BINARY) as worker:
            view = worker.call("open", root=root)
            self.assertEqual([gap["path"] for gap in view["coverage_gaps"]], [groovy])
            without = worker.call("view", base=view["view"], files={"app/Store.kt": None})
            self.assertEqual(without["coverage_gaps"], [])
            text = (self.root / "app/Store.kt").read_text()
            again = worker.call("view", base=without["view"], files={"app/Store.kt": text})
            self.assertEqual(again["coverage_gaps"], view["coverage_gaps"])


class Members(JvmScenario):
    """Decide a member by the type it is used on."""

    def test_dispatch(self):
        """A call through an interface is covered by its contract.

        A call on the class or on a value with a checked type reaches the implementation.
        An unrelated class with the same method, another implementation and an overload are
        ruled out.
        """
        circle, shape = "shapes.ShapesKt.Circle.draw", "shapes.ShapesKt.Shape.draw"
        name, label = "shapes.ShapesKt.Named.name", "shapes.ShapesKt.Label.name"
        review = self.compare_scenario(
            "kotlin/dispatch",
            [circle, f"{circle}#2", shape, name, label],
            inspect=["uses.UsesKt.checked"],
        )
        on_circle = "direct created nullable nullable cast"
        on_shape = "byContract manyByContract bounded"
        others = "unrelated otherShape"
        self.assert_uses(
            review,
            circle,
            reaches=f"{on_circle} checked chosen",
            covered=f"{on_shape} chosen",
            unknown="untyped",
            ruled_out=f"{others} twoArguments",
        )
        self.assert_uses(
            review,
            shape,
            reaches=f"{on_shape} checked chosen chosen",
            unknown="untyped",
            ruled_out=f"{others} {on_circle} twoArguments",
        )
        self.assert_uses(
            review,
            f"{circle}#2",
            reaches="twoArguments",
            ruled_out=f"{on_circle} {on_shape} {others} checked chosen chosen untyped",
        )
        self.assert_uses(review, name, reaches="checkedInterface")
        self.assert_uses(review, label, covered="checkedInterface")
        self.assertEqual(
            review.obligations(),
            {
                (circle, shape),
                ("shapes.ShapesKt.Cube.draw", shape),
                ("shapes.ShapesKt.Cube.volume", "shapes.ShapesKt.Solid.volume"),
                (label, name),
            },
        )
        (call,) = [
            c for c in review.callees["uses.UsesKt.checked"]["callees"] if "draw" in c["expression"]
        ]
        self.assertEqual({d["id"] for d in call["definitions"]}, {circle, shape})
        receivers = [d["message"] for d in review.lint["diagnostics"]]
        self.assertEqual(len(receivers), 1, receivers)
        self.assertIn("unknown receiver shape for draw", receivers[0])

    def test_delegation_and_super(self):
        """A class that forwards an interface with ``by`` has all members of that interface.

        Each implementation can run. ``super`` runs the next one up, or the one it names.
        """
        put = {c: f"store.StoreKt.{c}.put" for c in ("Store", "Disk", "Other", "Logged")}
        size = {c: f"store.StoreKt.{c}.size" for c in ("Store", "Disk", "Counting", "Louder")}
        review = self.compare_scenario(
            "kotlin/delegation_and_super", [*put.values(), *size.values()]
        )
        self.assert_uses(review, put["Store"], reaches="counted", ruled_out="other Louder.put")
        self.assert_uses(review, put["Disk"], covered="counted", ruled_out="other Louder.put")
        self.assert_uses(review, put["Other"], reaches="other", ruled_out="counted Louder.put")
        self.assert_uses(
            review, put["Logged"], reaches="Louder.put", covered="counted", ruled_out="other"
        )
        self.assert_uses(
            review, size["Store"], reaches="Counting.size Louder.size", ruled_out="countedSize"
        )
        self.assert_uses(
            review, size["Disk"], covered="Counting.size", ruled_out="Louder.size countedSize"
        )
        self.assert_uses(
            review,
            size["Counting"],
            reaches="countedSize",
            covered="Counting.size",
            ruled_out="Louder.size",
        )

    def test_extensions(self):
        """An extension function is chosen by the imports and by the type it extends.

        A member comes first, for certain where it takes no arguments.
        """
        names = ["format", "format#2", "round", "pay", "describe", "euros", "Bank.deposit"]
        unit = {name: f"money.MoneyKt.{name}" for name in names}
        hidden = "hidden.HiddenKt.format"
        review = self.compare_scenario("kotlin/extensions", [*unit.values(), hidden])
        self.assert_uses(
            review,
            unit["format"],
            reaches="formatted renamed safe implicit reference app.AppKt",
            ruled_out="coin text hidden",
        )
        self.assert_uses(
            review,
            unit["format#2"],
            reaches="coin app.AppKt",
            ruled_out="formatted renamed safe implicit reference text hidden",
        )
        self.assert_uses(
            review,
            hidden,
            reaches="hidden",
            ruled_out="formatted safe implicit reference coin text app.AppKt",
        )
        self.assert_uses(review, unit["round"], ruled_out="memberFirst")
        self.assert_uses(review, unit["pay"], unknown="either")
        self.assert_uses(review, unit["describe"], reaches="described")
        self.assert_uses(review, unit["euros"], reaches="euros")
        self.assert_uses(review, unit["Bank.deposit"], reaches="inBank Bank.run")

    def test_properties(self):
        """Reads run a getter and writes a setter.

        ``+=`` does both. A property that the constructor declares takes the place of the one it
        overrides.
        """
        names = ["Settings.limit", "Stored.limit", "Stored.level", "Stored.level#2", "started"]
        unit = {name: f"settings.SettingsKt.{name}" for name in [*names, "counter"]}
        review = self.compare_scenario("kotlin/properties", list(unit.values()))
        self.assert_uses(
            review,
            unit["Stored.limit"],
            reaches="reads topLevel throughDelegate",
            covered="readsContract",
            ruled_out="readsFixed shadowed",
        )
        self.assert_uses(
            review,
            unit["Settings.limit"],
            reaches="readsContract",
            unknown="throughDelegate",
            ruled_out="reads topLevel readsFixed shadowed",
        )
        reads = [
            s["owner"].split("Kt.")[-1] for s in review.sites(unit["Stored.level"], kind="read")
        ]
        self.assertEqual(reads, ["readsAndWrites", "readsLevel"])
        self.assert_uses(review, unit["Stored.level#2"], reaches="writes readsAndWrites")
        self.assert_uses(review, unit["started"], reaches="topLevel", ruled_out="shadowed")
        self.assertEqual(
            Counter(s["kind"] for s in review.sites(unit["counter"], answer="reaches")),
            {"read": 1, "write": 1},
        )

    def test_a_property_that_holds_a_function(self):
        """Calling a property with a getter gives the result of its function or ``invoke``."""
        store, shelf = "shop.KitKt.Store.save", "shop.KitKt.Shelf.save"
        review = self.compare_scenario("kotlin/function_properties", [store, shelf])
        always, member = ["byOperator", "topLevel"], ["member"]
        everywhere = sorted(always + member)
        for old, target, reaches, ruled_out in (
            (True, store, always, member),
            (True, shelf, member, always),
            (False, store, everywhere, []),
            (False, shelf, [], everywhere),
        ):
            with self.subTest(target=target, old=old):
                self.assertEqual(self.uses(review, target, "reaches", old=old), reaches)
                self.assertEqual(self.uses(review, target, "ruled_out", old=old), ruled_out)
                self.assertEqual(self.uses(review, target, "unknown", old=old), [])

    def test_a_property_that_overrides_a_java_getter(self):
        """Kotlin reads ``getTitle()`` of a Java class as ``title``.

        A class with a property of that name of its own is another one.
        """
        source = (
            "package ui\n"
            "class Page : JPanel() {\n"
            '    override fun getTitle() = "page"\n'
            "    override fun setTitle(title: String) {}\n"
            "}\n"
            'class Book { val title = "book" }\n'
            "fun shown(page: Page) = page.title\n"
            "fun called(page: Page) = page.getTitle()\n"
            'fun changed(page: Page) { page.title = "x" }\n'
            "fun other(book: Book) = book.title\n"
        )
        getter, setter = "ui.PageKt.Page.getTitle", "ui.PageKt.Page.setTitle"
        review = self.compare(
            {"Page.kt": source}, {"Page.kt": source.replace('"page"', '"p"')}, [getter, setter]
        )
        self.assert_uses(review, getter, reaches="shown called", ruled_out="other")
        self.assert_uses(review, setter, reaches="changed")


class Calls(JvmScenario):
    """Follow constructors, operators, references and function literals."""

    def test_constructors(self):
        """Each constructor is called with its own arguments, and ``init`` runs with all of them.

        ``copy`` and ``component1`` of a data class are made from the primary constructor.
        """
        task = "build.BuildKt.Task.constructor"
        point, pixel = "build.BuildKt.Point.constructor", "build.BuildKt.Pixel.constructor"
        slow, label = "build.BuildKt.Mode.SLOW.label", "build.BuildKt.Mode.label"
        mode = "build.BuildKt.Mode.constructor"
        review = self.compare_scenario(
            "kotlin/constructors",
            [task, f"{task}#2", f"{task}#3", point, pixel, mode, slow, label],
        )
        primary = "Special.constructor one named maker Task.constructor#3"
        self.assert_uses(review, task, reaches=primary, ruled_out="three Later.constructor")
        self.assert_uses(review, f"{task}#2", reaches=f"{primary} three Later.constructor")
        self.assert_uses(
            review,
            f"{task}#3",
            reaches="three maker Later.constructor",
            ruled_out="Special.constructor one named Task.constructor#3",
        )
        self.assert_uses(review, point, reaches="moved parts parts point")
        self.assert_uses(review, pixel)
        self.assert_uses(review, mode, reaches="Mode.FAST Mode.SLOW")
        self.assertEqual(self.uses(review, slow, "reaches", kind="call"), ["mode"])
        self.assert_uses(review, label, reaches="mode")

    def test_operators(self):
        """An operator calls the function of its name on the left side, ``in`` on the right one.

        Numbers and lists have operators of the library.
        """
        names = ["plus", "get", "set", "contains", "invoke", "component1", "unaryMinus", "dot"]
        unit = {name: f"math.VecKt.Vec.{name}" for name in names}
        remembered = [f"math.VecKt.Remembered.{name}" for name in ("getValue", "setValue")]
        ordered = "math.VecKt.Vec.compareTo"
        review = self.compare_scenario(
            "kotlin/operators",
            [*unit.values(), *remembered, ordered],
            inspect=["math.VecKt.called"],
        )
        self.assert_uses(review, unit["plus"], reaches="sum added", ruled_out="numbers Vec.plus")
        self.assert_uses(review, unit["get"], reaches="first", ruled_out="list")
        self.assert_uses(review, unit["set"], reaches="store")
        self.assert_uses(review, unit["contains"], reaches="holds")
        self.assert_uses(review, unit["invoke"], reaches="called")
        self.assert_uses(review, unit["component1"], reaches="split")
        self.assert_uses(review, unit["unaryMinus"], reaches="negated", ruled_out="Vec.unaryMinus")
        self.assert_uses(review, unit["dot"], reaches="infix")
        for target in remembered:
            self.assert_uses(review, target, reaches="remembered")
        self.assert_uses(review, ordered)
        self.assertIn((ordered, "convention.compareTo"), review.obligations())
        (call,) = review.callees["math.VecKt.called"]["callees"]
        self.assertEqual([d["id"] for d in call["definitions"]], [unit["invoke"]])

    def test_operators_on_constants(self):
        """An extension operator is found where a number or a string is on its left side.

        ``in`` calls it on the right side. A sign of a number is never an extension.
        """
        names = ["times", "times#2", "unaryPlus", "Line.end", "contains", "draw"]
        units = [f"units.UnitsKt.{name}" for name in names]
        times, longs, line, end, contains, draw = units
        review = self.compare_scenario("kotlin/numbers", units)
        self.assertEqual({u["id"] for u in review.diff["units"]}, {times})
        hidden = "intDouble intLong unread"
        module = "app.ConstantsKt"
        for old in (False, True):
            after = [] if old else ["times"]
            self.assertEqual(
                self.uses(review, times, "reaches", old=old),
                sorted([module, "double", "drawn", "variable", *after]),
            )
            self.assertEqual(
                self.uses(review, times, "ruled_out", old=old), sorted(["long", *hidden.split()])
            )
            self.assertEqual(self.uses(review, times, "unknown", old=old), [])
            self.assertEqual(self.uses(review, longs, "reaches", old=old), [module, "long"])
        self.assert_uses(review, line, reaches="line")
        self.assert_uses(review, end, reaches="line")
        self.assert_uses(review, contains, reaches="inside")
        self.assert_uses(review, draw, reaches="drawn")

    def test_types_of_numbers(self):
        """The suffix and size of a constant and both operands of an operator give the type.

        Of two different operands the type of each is possible.
        """
        names = ["Float", "Double", "Long", "Int", "UInt", "ULong", "Char", "String"]
        units = ["units.UnitsKt.show", *(f"units.UnitsKt.show#{i}" for i in range(2, 9))]
        review = self.compare_scenario("kotlin/numbers", units)
        mixed = {
            "Double": ["doubleInt", "intDouble"],
            "Long": ["intLong"],
            "Int": ["chars", "intDouble", "intLong", "moved", "unread"],
            "Char": ["chars", "joined", "moved"],
            "String": ["joined"],
        }
        constants = {f"show{name}" for name in names} - {"showChar", "showString"}
        operators = {"chars", "doubleInt", "intDouble", "intLong", "joined", "moved", "unread"}
        for name, unit in zip(names, units, strict=True):
            own = {*mixed.get(name, []), f"show{name}"} & (constants | operators)
            unknown = {"unread"} - own
            self.assert_uses(
                review,
                unit,
                reaches=" ".join(own),
                unknown=" ".join(unknown),
                ruled_out=" ".join((constants | operators) - own - unknown),
            )

    def test_parts_by_name(self):
        """``(val address = mail) = person`` reads the property, ``[val mail]`` a component.

        The variable gets the type of the property, also in a function literal and a loop.
        """
        names = ["Person.mail", "Firm.mail", "Person.name", "Person.component1"]
        unit = {name: f"people.PeopleKt.{name}" for name in [*names, "Mail.send", "Letter.send"]}
        review = self.compare_scenario("kotlin/parts_by_name", list(unit.values()))
        by_name = "renamed sameName unused literal loop"
        classes = "classOfPart classOfProperty classOfOwn"
        variables = "sameName byPlace"
        self.assert_uses(
            review,
            unit["Person.mail"],
            reaches=f"{by_name} {classes} Person.component1",
            ruled_out=f"otherClass {variables}",
        )
        self.assert_uses(
            review,
            unit["Firm.mail"],
            reaches="otherClass",
            ruled_out=f"{by_name} {classes} Person.component1 {variables}",
        )
        self.assert_uses(review, unit["Person.name"], reaches="renamed")
        self.assert_uses(review, unit["Person.component1"], reaches="byPlace")
        sent = "renamed sameName literal loop byPlace"
        self.assert_uses(review, unit["Mail.send"], reaches=sent, ruled_out="otherClass")
        self.assert_uses(review, unit["Letter.send"], reaches="otherClass", ruled_out=sent)

    def test_calls_before_a_class_literal(self):
        """``person.load(make())::class`` runs both functions; a path of names is a reference."""
        load, build = "people.PeopleKt.Person.load", "people.PeopleKt.build"
        person = "people.PeopleKt.Person"
        review = self.compare_scenario("kotlin/parts_by_name", [load, build, person])
        calls = ["classOfPart", "classOfResult"]
        for old in (False, True):
            self.assertEqual(self.uses(review, load, "reaches", old=old, kind="call"), calls)
            made = calls if old else ["Person.mail", *calls]
            self.assertEqual(self.uses(review, build, "reaches", old=old, kind="call"), made)
            self.assertEqual(
                self.uses(review, person, "reaches", old=old, kind="reference"), ["classByName"]
            )

    def test_references(self):
        """References, string templates, annotations and names in other files are uses.

        A qualified name counts in a string and in a configuration file.
        """
        unit = {
            name: f"refs.RefsKt.{name}"
            for name in ("save", "Files.open", "Reader", "Reader.read", "Reader.Factory.create")
        }
        marker = "refs.RefsKt.Marker.constructor"
        review = self.compare_scenario("kotlin/references", [*unit.values(), marker])
        kinds = {(s["owner"].split("Kt.")[-1], s["kind"]) for s in review.sites(unit["save"])}
        self.assertEqual(kinds, {("passed", "reference"), ("inText", "call")})
        self.assert_uses(review, unit["Files.open"], reaches="ofObject")
        self.assert_uses(review, unit["Reader.read"], reaches="ofValue ofClass created")
        self.assert_uses(review, unit["Reader.Factory.create"], reaches="created createdByName")
        self.assert_uses(review, marker, reaches="marked")
        named = review.sites(unit["Reader"], kind="name_in_text", answer="reaches")
        self.assertEqual({s["path"] for s in named}, {"Uses.kt", "plugin.xml"})

    def test_function_literals(self):
        """The called function gives ``it``, a named parameter and ``this`` their types.

        A function of the project does it by its declaration, one of the library by its name.
        For a function that Codalu does not know they stay unknown.
        """
        node, leaf = "flow.FlowKt.Node.visit", "flow.FlowKt.Leaf.visit"
        review = self.compare_scenario("kotlin/function_literals", [node, leaf])
        nodes = (
            "let named items pairs values ownFunction ownReceiver innerIt result visitor "
            "watcher loop chosen"
        )
        leaves = "leaves ownReceiver"
        self.assert_uses(review, node, reaches=nodes, unknown="unread", ruled_out=leaves)
        self.assert_uses(review, leaf, reaches=leaves, unknown="unread", ruled_out=nodes)


class LookAlikes(JvmScenario):
    """Names that an easy reading takes for something else. Each case was once wrong."""

    def look(self, *targets):
        """Compare the scenario ``look_alikes`` with a version that has one more line.

        Args:
            targets: Unit names below the package ``look``.

        Returns:
            The review.
        """
        files = load_scenario("kotlin/look_alikes")
        added = {"Far.kt": files["Far.kt"] + "\nfun more() = 1\n"}
        return self.compare(files, added, [f"look.{target}" for target in targets])

    def test_super_in_a_literal(self):
        """``super`` in a literal is the base of the class, not of the literal's receiver.

        The bare name beside it is a member of the receiver.
        """
        disk, queue = "StoresKt.Disk.put", "StoresKt.Queue.put"
        review = self.look(disk, queue)
        for target in (disk, queue):
            own = f"look.{target}"
            self.assertEqual(self.uses(review, own, "reaches").count("Checked.put"), 1)
            self.assertEqual(self.uses(review, own, "ruled_out").count("Checked.put"), 1)
        self.assertEqual(
            [s["expression"] for s in review.sites(f"look.{disk}", answer="reaches")],
            ["super.put", "store.put"],
        )

    def test_either_of_two_classes(self):
        """``if (first) Disk() else Memory()`` can be each of them, and not a third class."""
        names = {name: f"StoresKt.{name}.put" for name in ("Store", "Disk", "Memory", "Queue")}
        review = self.look(*names.values())
        for name in ("Store", "Disk", "Memory"):
            self.assertIn("either", self.uses(review, f"look.{names[name]}", "reaches"))
        self.assertIn("either", self.uses(review, f"look.{names['Queue']}", "ruled_out"))

    def test_parameters_of_a_constructor(self):
        """An initial value sees the parameter ``limit``.

        A getter runs later and calls the function.
        """
        self.assert_uses(
            self.look("ScopesKt.limit"),
            "look.ScopesKt.limit",
            reaches="Bounds.later",
            ruled_out="Bounds",
        )

    def test_companion_of_an_interface(self):
        """A class has the companion members of its base class, but not those of an interface."""
        create, made = "ScopesKt.create", "ScopesKt.Made.Companion.create"
        review = self.look(create, made)
        self.assert_uses(review, f"look.{create}", reaches="Maker.make")
        self.assert_uses(review, f"look.{made}", ruled_out="Maker.make")

    def test_class_in_an_object(self):
        """A class nested in an object sees the object's members without ``inner``."""
        help_, method = "ScopesKt.help", "ScopesKt.Tools.help"
        review = self.look(help_, method)
        self.assert_uses(review, f"look.{help_}", ruled_out="Tools.Nested.ask")
        self.assert_uses(review, f"look.{method}", reaches="Tools.Nested.ask")

    def test_parameter_that_is_no_function(self):
        """A ``Boolean`` parameter does not take the call of an extension function of its name."""
        self.assert_uses(
            self.look("ScopesKt.transform#2"), "look.ScopesKt.transform#2", reaches="shout"
        )

    def test_invoke_of_a_companion(self):
        """``Page(1, 2)`` calls the companion's ``invoke`` if no constructor takes two arguments."""
        invoke, constructor = "BuiltKt.Page.Companion.invoke", "BuiltKt.Page.constructor"
        review = self.look(invoke, constructor)
        self.assertEqual(self.uses(review, f"look.{invoke}", "reaches"), ["paged"])
        self.assert_uses(
            review,
            f"look.{constructor}",
            reaches="Page.Companion.invoke",
            ruled_out="paged",
        )

    def test_write_through_an_abstract_property(self):
        """A write to an abstract ``var`` runs the setter of the class that implements it."""
        self.assert_uses(
            self.look("BuiltKt.Kept.count#2"), "look.BuiltKt.Kept.count#2", reaches="raise"
        )

    def test_overloads_by_type(self):
        """Overloads that differ only in the types are all listed as reached."""
        for target in ("BuiltKt.Printer.print", "BuiltKt.Printer.print#2"):
            self.assert_uses(self.look(target), f"look.{target}", reaches="printed")

    def test_literals_of_unknown_functions(self):
        """``states.update { … }`` calls a library function that Codalu does not know.

        The function of the same name in the project must not give ``it`` its type. A renamed
        import and an interface with an extension method do give a type.
        """
        state, door = "LiteralsKt.State.closed", "LiteralsKt.Door.closed"
        review = self.look(state, door, "LiteralsKt.update")
        self.assert_uses(
            review, f"look.{state}", unknown="library", ruled_out="project renamed painted"
        )
        self.assert_uses(
            review, f"look.{door}", unknown="library", reaches="project renamed painted"
        )
        self.assert_uses(review, "look.LiteralsKt.update", reaches="project", ruled_out="library")


class Edits(JvmScenario):
    """Compare an incremental view with a fresh one after an edit of one thing."""

    BASE = load_scenario("kotlin/edits")

    def edit(self, path, before, after, targets, **options):
        """Replace one text in the scenario ``edits``.

        Args:
            path: File to change.
            before: Text that occurs once.
            after: Its replacement.
            targets: Qualified names to query.
            options: Further arguments of ``compare``.

        Returns:
            The review.
        """
        self.assertEqual(self.BASE[path].count(before), 1, before)
        changed = self.BASE[path].replace(before, after)
        return self.compare(self.BASE, {path: changed}, targets, **options)

    def test_package_header(self):
        """A file that moves to another package takes its functions out of sight."""
        old, new = "lib.LibKt.help", "other.LibKt.help"
        review = self.edit("Lib.kt", "package lib", "package other", [old, new])
        self.assertEqual(self.uses(review, old, "reaches", old=True), ["sameName"])
        self.assertEqual(self.uses(review, old, "unknown"), ["sameName"])
        self.assertEqual(self.uses(review, new, "ruled_out"), ["sameName"])

    def test_companion_object(self):
        """Without ``companion`` a nested object no longer lends its members to the class."""
        target = "lib.ModelKt.Model.Tools.make"
        review = self.edit("Model.kt", "companion object Tools", "object Tools", [target])
        self.assertEqual(self.uses(review, target, "reaches", old=True), ["made"])
        self.assertEqual(self.uses(review, target, "ruled_out"), ["made"])

    def test_delegation(self):
        """Without ``by`` the class has no member from another implementation."""
        target = "lib.ModelKt.Plain.run"
        review = self.edit("Model.kt", " : Runner by inner", " : Runner by Fast()", [target])
        self.assertEqual(self.uses(review, target, "covered"), ["forwarded"])
        gone = self.edit(
            "Model.kt",
            " : Runner by inner",
            " : Runner { override fun run() = inner.run() }",
            [target],
        )
        self.assertEqual(self.uses(gone, target, "covered", old=True), ["forwarded"])
        self.assertEqual(self.uses(gone, target, "ruled_out"), ["forwarded", "unread"])

    def test_data_class(self):
        """A class that is no data class has no ``component1``."""
        target = "lib.ModelKt.Pair2.constructor"
        review = self.edit("Model.kt", "data class Pair2", "class Pair2", [target])
        self.assertEqual(self.uses(review, target, "reaches", old=True), ["taken", "taken"])
        self.assertEqual(self.uses(review, target, "ruled_out"), ["taken", "taken"])

    def test_inferred_result(self):
        """The type of ``fun f() = value`` changes with the value.

        So a caller in another file runs something else.
        """
        fast, plain = "lib.ModelKt.Fast.run", "lib.ModelKt.Plain.run"
        review = self.edit(
            "Model.kt", "fun chosen() = Plain()", "fun chosen() = Fast()", [fast, plain]
        )
        for target, old, answer in (
            (plain, True, "reaches"),
            (fast, True, "ruled_out"),
            (fast, False, "reaches"),
            (plain, False, "ruled_out"),
        ):
            self.assertIn("inferred", self.uses(review, target, answer, old=old))

    def test_extended_type(self):
        """An extension function that extends another class is no longer called."""
        target = "lib.ModelKt.speed"
        review = self.edit("Model.kt", "fun Fast.speed()", "fun Plain.speed()", [target])
        self.assertEqual(self.uses(review, target, "reaches", old=True), ["extended"])
        self.assertEqual(self.uses(review, target, "ruled_out"), ["extended"])

    def test_open_class(self):
        """A class that was not read may derive from an open class.

        It can be a Scala class of the project.

        It cannot derive from a final one.
        """
        target = "lib.ModelKt.Fast.run"
        review = self.edit("Model.kt", "\nclass Fast", "\nopen class Fast", [target])
        self.assertEqual(self.uses(review, target, "ruled_out", old=True).count("unread"), 1)
        self.assertEqual(self.uses(review, target, "unknown"), ["unread"])

    def test_literal_of_another_function(self):
        """Only the body of a function changes, and with it the receiver of a literal in it."""
        fast, plain = "lib.ModelKt.Fast.run", "lib.ModelKt.Plain.run"
        review = self.edit(
            "App.kt", "with(Plain()) { run() }", "with(Fast()) { run() }", [fast, plain]
        )
        self.assertEqual(self.uses(review, plain, "reaches", old=True), ["inferred", "literal"])
        self.assertEqual(self.uses(review, plain, "reaches"), ["inferred"])
        self.assertIn("literal", self.uses(review, fast, "reaches"))

    def test_error_and_repair(self):
        """A file with a syntax error reports a gap, and its words stay possible uses.

        The file keeps its place in the package.
        """
        target = "lib.LibKt.help"
        review = self.edit(
            "SameName.kt", "= help()", "= help(", [target], gaps={"SameName.kt": "at line 3"}
        )
        self.assertEqual(self.uses(review, target, "reaches", old=True), ["sameName"])
        (word,) = review.sites(target)
        self.assertEqual((word["answer"], word["kind"]), ("unknown", "text"))
        self.assertEqual(word["owner"], "lib.SameNameKt")


class Texts(JvmScenario):
    """Read files as editors and other systems write them."""

    def test_line_ends_and_marks(self):
        """Positions are those of the file, also after Windows line ends and long characters."""
        source = (
            "package app\r\n\r\n/** Ändert\r\n *  nichts. */\r\nfun save(text: String) = 1\r\n\r\n"
            'fun run() = "é\U0001f34c" + save("ü") + save("b")\r\n'
        )
        target = "app.AppKt.save"
        review = self.compare(
            {"App.kt": source},
            {"App.kt": source.replace("= 1", "= 2")},
            [target],
            outline=["App.kt"],
        )
        calls = review.sites(target)
        text = source.replace("= 1", "= 2").encode()
        self.assertEqual(
            [text[s["start"] : s["end"]].decode() for s in calls], ['save("ü")', 'save("b")']
        )
        self.assertEqual({s["line"] for s in calls}, {7})
        (unit,) = [u for u in review.outlines["App.kt"]["units"] if u["name"] == "save"]
        self.assertEqual(unit["doc"], "Ändert\n nichts.")
        self.assertEqual((unit["line"], unit["end_line"]), (3, 5))
        self.assertEqual(unit["signature"], "fun save(text: String)")

    def test_byte_order_mark(self):
        """A byte order mark on disk is no part of the text and moves no position."""
        source = "package app\nfun save() = 1\nfun run() = save()\n"
        path = self.root / "App.kt"
        path.write_bytes(b"\xef\xbb\xbf" + source.encode())
        with Worker(BINARY) as worker:
            view = worker.call("open", root=str(self.root))
            self.assertEqual(view["coverage_gaps"], [])
            reply = worker.call("impact", view=view["view"], targets=["app.AppKt.save"])
        (call,) = reply["sites"]
        self.assertEqual((call["start"], call["end"]), (source.rindex("save"), len(source) - 1))

    def test_nesting(self):
        """A file that nests too deeply to parse gives a gap and does not end the worker."""
        call = "fun run() = save()\n"
        deep = f"val x = {'(' * 60_000}1{')' * 60_000}\n"
        target = "SaveKt.save"
        review = self.compare(
            {"Save.kt": "fun save() = 1\n", "Deep.kt": call},
            {"Deep.kt": call + deep},
            [target],
            gaps={"Deep.kt": "too deeply nested"},
        )
        self.assertEqual(review.answers(target, old=True), {"DeepKt.run": "reaches"})
        self.assertEqual(review.answers(target), {"DeepKt": "unknown"})

    def test_what_is_not_modelled(self):
        """A type check in a contract and a context receiver without a name give gaps."""
        source = (
            "package app\n"
            "import kotlin.contracts.contract\n"
            "fun isCircle(x: Any): Boolean {\n"
            "    contract { returns(true) implies (x is String) }\n"
            "    return x is String\n"
            "}\n"
            "context(Logger) fun logged() = 1\n"
        )
        self.compare(
            {"App.kt": source, "Plain.kt": "package app\nfun contract(x: Int) = x\n"},
            {"App.kt": source.replace("= 1", "= 2")},
            ["app.AppKt.logged"],
            gaps=["App.kt"],
        )
