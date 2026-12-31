"""TypeScript review scenarios using synthetic checkouts in temporary directories.

Each comparison writes fixture files into a temporary directory and runs four
local ``codalu`` workers without compiling or executing TypeScript. One test also
runs a worker of its own on a second temporary directory.
"""

import tempfile
from pathlib import Path

from scenario import BINARY, Scenario, Worker, load_scenario, write_files

BASE = """class Shape {
    /** Draw on the selected canvas. */
    draw(): void {}
}
class Square extends Shape { draw(): void {} }
class Circle extends Shape {
    /** Draw a circle. */
    draw(): void {}
}
"""
TARGET = "drawing.Circle.draw"


class TypeScriptProjects(Scenario):
    """Check dispatch, module and tsconfig resolution, implements comments and syntax forms."""

    def drawing(self, body, **options):
        """Run all four temporary indexing modes for a change to Circle.draw's JSDoc.

        Args:
            body: TypeScript appended to the example in both versions.
            options: Extra checks or view settings passed to Scenario.compare.

        Returns:
            Paired results for the original and edited TypeScript module.
        """
        source = BASE + body
        return self.compare(
            {"drawing.ts": source},
            {"drawing.ts": source.replace("Draw a circle.", "Draw in a new window.")},
            [TARGET],
            **options,
        )

    def test_receivers(self):
        """Narrow base types, retain unknowns and distinguish optional and union access."""
        result = self.compare_scenario("typescript/receivers", [TARGET])
        self.assert_calls(
            result,
            TARGET,
            [
                ("drawing.abstract", "covered"),
                ("drawing.exact", "reaches"),
                ("drawing.narrow", "reaches"),
                ("drawing.unchecked", "unknown"),
                ("drawing.optional", "ruled_out"),
                ("drawing.union", "reaches"),
                ("drawing.callOptional", "reaches"),
                ("drawing.bracket", "reaches"),
                ("drawing.constructed", "reaches"),
            ],
        )
        self.assertEqual(result.diff["candidates"], [TARGET])

    def test_structural_transfer(self):
        """A hand-over binds overrides and reaches base interfaces transitively."""
        result = self.compare_scenario(
            "typescript/structural_transfer",
            ["app.Drawable.draw", "app.Ball.draw", "app.Blue.draw", "app.Other.draw"],
        )
        self.assertEqual(
            {
                o["implementation"]
                for o in result.bindings[False]["obligations"]
                if o["declaration"] == "app.Drawable.draw" and o["check"] == "compatibility"
            },
            {"app.Ball.draw", "app.Blue.draw"},
        )
        for name in ("Blue", "Ball", "Other"):
            self.assert_calls(result, f"app.{name}.draw", [("app.render", "covered")])

    def test_storage(self):
        """Annotated return and typed array assignment create direct hand-over witnesses."""
        source = """interface Drawable { draw(): void }
class Ball { draw(): void {} }
function make(): Drawable { return new Ball() }
function save() {
    const items: Drawable[] = [new Ball()]
    return items
}
"""
        result = self.compare(
            {"app.ts": source},
            {"app.ts": source.replace("void {}", "void { return }")},
            ["app.Ball.draw"],
        )
        rows = [
            o
            for o in result.bindings[False]["obligations"]
            if o["declaration"] == "app.Drawable.draw"
        ]
        self.assertEqual(len(rows), 1)
        self.assertCountEqual(
            [w["location"]["owner"] for w in rows[0]["witnesses"]],
            ["app.make", "app.save"],
        )

    def test_arrows(self):
        """Named arrows own their calls, while inline callback calls belong to their caller."""
        result = self.drawing(
            """
const paint = (x: Circle) => x.draw()
const skipped = (x: Square) => x.draw()
function mapAll(items: Circle[]) { return items.map(x => x.draw()) }
function run(draw: (x: Circle) => void) { draw(new Circle()) }
""",
            outline=["drawing.ts"],
        )
        self.assert_calls(
            result,
            TARGET,
            [
                ("drawing.paint", "reaches"),
                ("drawing.skipped", "ruled_out"),
                ("drawing.mapAll", "reaches"),
            ],
        )
        self.assertIn("paint", {u["name"] for u in result.outlines["drawing.ts"]["units"]})

    def test_explicit_implements(self):
        """Explicit implementations and their subclasses must keep the interface promise."""
        source = """interface Task { run(): void }
class Job implements Task { run() {} }
class Child extends Job { run() {} }
function execute(t: Task) { t.run() }
"""
        result = self.compare(
            {"app.ts": source},
            {"app.ts": source.replace("run(): void", "run(): string")},
            ["app.Task.run", "app.Child.run"],
        )
        self.assertEqual(
            result.obligations(),
            {
                ("app.Child.run", "app.Job.run"),
                ("app.Job.run", "app.Task.run"),
                ("app.Child.run", "app.Task.run"),
            },
        )
        self.assert_calls(result, "app.Child.run", [("app.execute", "covered")])

    def test_accessors(self):
        """Read/write distinctions include update expressions and compound assignment."""
        source = """class Count {
    get value(): number { return 0 }
    set value(n: number) {}
}
function get(c: Count) { return c.value }
function set(c: Count) { c.value = 4 }
function both(c: Count) { c.value++; c.value += 1 }
"""
        first, second = "app.Count.value", "app.Count.value#2"
        result = self.compare(
            {"app.ts": source}, {"app.ts": source.replace("return 0", "return 2")}, [first, second]
        )
        self.assert_calls(
            result,
            first,
            [("app.get", "reaches"), ("app.both", "reaches"), ("app.both", "reaches")],
            kinds=("read", "write"),
        )
        self.assert_calls(
            result,
            second,
            [("app.set", "reaches"), ("app.both", "reaches"), ("app.both", "reaches")],
            kinds=("read", "write"),
        )

    def test_reexports(self):
        """Swap the re-export and follow both aliases to the untouched caller."""
        result = self.compare_scenario("typescript/reexports", ["local.save", "remote.save"])
        self.assertTrue({"local.save", "remote.save"}.issubset(result.diff["candidates"]))
        for old, target in [(True, "local.save"), (False, "remote.save")]:
            self.assert_calls(result, target, [("app.run", "reaches")], old=old)

    def test_module_forms(self):
        """Follow default and namespace imports and retain nested calls."""
        module = """export default function write(x: string) { return x }
export class File { read(): string { return "" } }
export function open(): File { return new File() }
"""
        caller = """import put from "./store.js"
import * as db from "./store.js"
export function sync() { put(db.open().read()) }
"""
        targets = ["store.write", "store.open", "store.File.read"]
        result = self.compare(
            {"store.ts": module, "app.ts": caller},
            {"store.ts": module.replace("return x", "return x.trim()")},
            targets,
            inspect=["app.sync"],
        )
        for t in targets:
            self.assert_calls(result, t, [("app.sync", "reaches")])
        self.assertEqual(
            {d["id"] for c in result.callees["app.sync"]["callees"] for d in c["definitions"]},
            set(targets),
        )

    def test_overload_group(self):
        """Callers use one contract containing all overloads and the implementation."""
        module = """function printVal(x: string): void;
function printVal(x: number, y?: number): void;
function printVal(x: number|string, y?: number): void {}
function report(values: [number, number]) { printVal(...values) }
"""
        result = self.compare(
            {"app.ts": module},
            {"app.ts": module.replace("x: string", "x: boolean")},
            ["app.printVal"],
            outline=["app.ts"],
        )
        units = [u for u in result.outlines["app.ts"]["units"] if u["name"].startswith("printVal")]
        self.assertEqual(len(units), 1)
        self.assertEqual(len(units[0]["overloads"]), 2)
        self.assert_calls(result, "app.printVal", [("app.report", "reaches")])

    def test_broken_only_caller(self):
        """The only use, added by an edit that breaks parsing, is unknown and its file a gap."""
        result = self.compare(
            {"store.ts": "export function save() {}", "app.ts": "// empty"},
            {"app.ts": "save("},
            ["store.save"],
            gaps=["app.ts"],
        )
        self.assertEqual(result.answers("store.save"), {"app": "unknown"})
        self.assertEqual(result.sites("store.save", old=True), [])

    def test_tsconfig_paths_and_baseurl(self):
        """Resolve TypeScript path aliases and re-link cleanly when tsconfig.json changes."""
        result = self.compare_scenario(
            "typescript/tsconfig_paths_and_baseurl",
            ["src.storage.save", "alt.storage.save", "src.utils.index.fmt"],
        )
        self.assert_calls(result, "src.storage.save", [("src.app.run", "reaches")], old=True)
        self.assert_calls(result, "src.storage.save", [("src.app.run", "ruled_out")], old=False)
        self.assert_calls(result, "alt.storage.save", [("src.app.run", "ruled_out")], old=True)
        self.assert_calls(result, "alt.storage.save", [("src.app.run", "reaches")], old=False)
        self.assert_calls(result, "src.utils.index.fmt", [("src.app.run", "reaches")], old=False)

    def test_tsconfig_invalid_fallback(self):
        """A broken tsconfig reports a gap while relative imports still resolve."""
        result = self.compare_scenario(
            "typescript/tsconfig_invalid_fallback", ["local.save"], gaps=["tsconfig.json"]
        )
        self.assert_calls(result, "local.save", [("app.run", "reaches")])

    def test_structural_type_alias_and_property_signatures(self):
        """Object-type aliases, intersections, function properties and optional members."""
        result = self.compare_scenario(
            "typescript/structural_type_alias_and_property_signatures",
            ["app.Card.draw", "app.PaintedCard.draw", "app.BrokenCard.draw"],
            settings={
                "declared_bindings": [{"provider": "app.Card", "protocol": "app.Drawable"}],
            },
        )
        # Card was declared bound to Drawable, then broke its signature -> protocol_unmatches.
        self.assertEqual(
            {(u["provider"], u["protocol"]) for u in result.diff["protocol_unmatches"]},
            {("app.Card", "app.Drawable")},
        )
        # PaintedCard structurally matches both Drawable and ColoredDrawable as pending matches;
        # BrokenCard is missing required `width` so it must NOT match Drawable.
        pending = {
            (m["provider"], m["protocol"]) for m in result.bindings[False]["protocol_matches"]
        }
        self.assertIn(("app.PaintedCard", "app.Drawable"), pending)
        self.assertIn(("app.PaintedCard", "app.ColoredDrawable"), pending)
        self.assertNotIn(("app.BrokenCard", "app.Drawable"), pending)
        self.assertNotIn(("app.Card", "app.Drawable"), pending)
        self.assert_calls(
            result,
            "app.PaintedCard.draw",
            [("app.render", "covered"), ("app.renderColored", "covered")],
        )
        self.assert_calls(
            result,
            "app.BrokenCard.draw",
            [("app.render", "ruled_out"), ("app.renderColored", "ruled_out")],
        )

    def test_inline_codalu_implements_comment(self):
        """Inline // codalu: implements comments create conformance bindings and unmatches."""
        result = self.compare_scenario(
            "typescript/inline_codalu_implements_comment",
            ["app.Banner.draw", "app.Badge.draw", "app.Ribbon.draw"],
        )
        obligations = {
            (o["implementation"], o["declaration"], o["check"])
            for o in result.bindings[True]["obligations"]
            if o["declaration"] == "app.Drawable.draw"
        }
        self.assertEqual(
            obligations,
            {
                ("app.Banner.draw", "app.Drawable.draw", "conformance"),
                ("app.Badge.draw", "app.Drawable.draw", "conformance"),
                ("app.Ribbon.draw", "app.Drawable.draw", "conformance"),
            },
        )
        # Neither Banner nor Badge should be pending since both are explicitly bound by comment.
        self.assertEqual(result.bindings[True]["protocol_matches"], [])
        self.assertEqual(
            {(u["provider"], u["protocol"]) for u in result.diff["protocol_unmatches"]},
            {("app.Banner", "app.Drawable")},
        )

    def test_type_alias_union_resolution(self):
        """Non-generic TypeScript union aliases expand during receiver type resolution."""
        source = """class Circle { draw(): void {} }
class Square { draw(): void {} }
class Other { draw(): void {} }
type AnyShape = Circle | Square
function paint(s: AnyShape): void { s.draw() }
"""
        result = self.compare(
            {"app.ts": source},
            {"app.ts": source.replace("draw(): void {}", "draw(): void { return }", 1)},
            ["app.Circle.draw", "app.Other.draw"],
        )
        self.assert_calls(result, "app.Circle.draw", [("app.paint", "reaches")])
        self.assert_calls(result, "app.Other.draw", [("app.paint", "ruled_out")])

    def test_lexical_reassignment_in_callbacks_loops_and_aliases(self):
        """Reassignments to outer let bindings update declaring scope across closures and loops."""
        result = self.compare_scenario(
            "typescript/lexical_reassignment_in_callbacks_loops_and_aliases",
            ["app.Remote.open", "app.longFn", "app.shortFn"],
        )
        self.assert_calls(
            result,
            "app.Remote.open",
            [
                ("app.inCallback", "reaches"),
                ("app.inForOf", "reaches"),
                ("app.innerShadow", "ruled_out"),
                ("app.readActive", "reaches"),
            ],
        )
        self.assert_calls(result, "app.longFn", [("app.runCalc", "unknown")])
        self.assert_calls(result, "app.shortFn", [("app.runCalc", "unknown")])

    def test_reexport_does_not_shadow_local_scope(self):
        """Ensure export { run } from does not shadow local scope in the barrel."""
        result = self.compare_scenario(
            "typescript/reexport_does_not_shadow_local_scope", ["mid.run", "other.run"]
        )
        self.assert_calls(
            result,
            "mid.run",
            [("mid.callLocal", "reaches"), ("app.callPublic", "ruled_out")],
        )
        self.assert_calls(
            result,
            "other.run",
            [("mid.callLocal", "ruled_out"), ("app.callPublic", "reaches")],
        )

    def test_diamond_star_exports_and_barrel_cycle(self):
        """Diamond export * and cyclic barrels sharing one origin converge without false gaps."""
        result = self.compare_scenario(
            "typescript/diamond_star_exports_and_barrel_cycle",
            ["base.save"],
            gaps=["clash_barrel.ts"],
        )
        self.assert_calls(
            result, "base.save", [("app.useAll", "reaches"), ("app.useAll", "reaches")]
        )
        self.assertEqual(
            [g["cause"] for g in result.bindings[False]["coverage_gaps"]],
            ["ambiguous wildcard re-export clash"],
        )

    def test_aliased_reexport_and_tsconfig_extends_gaps(self):
        """Path-aliased missing re-exports and broken tsconfig extends emit coverage gaps."""
        res_alias = self.compare_scenario(
            "typescript/aliased_reexport_and_tsconfig_extends_gaps",
            ["src.mod.present"],
            gaps=["barrel.ts"],
        )
        self.assert_calls(res_alias, "src.mod.present", [("app.run", "reaches")])
        causes = [g["cause"] for g in res_alias.bindings[False]["coverage_gaps"]]
        self.assertTrue(any("@/mod.missing" in c for c in causes))
        self.assertTrue(any("@/absent.nope" in c for c in causes))
        self.assertFalse(any("react" in c for c in causes))

        res_ext = self.compare_scenario(
            "typescript/aliased_reexport_and_tsconfig_extends_gaps_2",
            ["local.save"],
            gaps=["tsconfig.json"],
        )
        self.assert_calls(res_ext, "local.save", [("app.run", "reaches")])

    def test_generalized_codalu_implements_comments(self):
        """Support single-line JSDoc, starless blocks, tabs, generics, and multiline export."""
        result = self.compare_scenario(
            "typescript/generalized_codalu_implements_comments",
            [
                "app.OneLineDoc.run",
                "app.StarlessBlock.run",
                "app.MultilineGeneric.get",
                "app.MultilineGeneric.put",
            ],
        )
        conformance = {
            (o["implementation"], o["declaration"], o["check"])
            for o in result.bindings[False]["obligations"]
        }
        self.assertEqual(
            conformance,
            {
                ("app.OneLineDoc.run", "app.Alpha.run", "conformance"),
                ("app.StarlessBlock.run", "app.Alpha.run", "conformance"),
                ("app.MultilineGeneric.get", "app.Gen.get", "conformance"),
                ("app.MultilineGeneric.put", "app.Multi.put", "conformance"),
            },
        )
        self.assertEqual(result.bindings[False]["protocol_matches"], [])

    def test_non_tsconfig_extends_overlay_and_broken_base(self):
        """Non-tsconfig extends work across overlays and broken extended bases report gaps."""
        files = {
            "tsconfig.json": '{"compilerOptions": {}}',
            "base.json": '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}',
            "src/mod.ts": "export function save(): void {}",
            "app.ts": 'import { save } from "@/mod"\nexport function run(): void { save() }',
        }
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_files(root, files)
            with Worker(BINARY) as client:
                v0 = client.call("open", root=str(root))["view"]
                extended_tsconfig = '{"extends": "./base.json"}'
                overlay = client.call("view", base=v0, files={"tsconfig.json": extended_tsconfig})
                self.assertEqual(overlay["coverage_gaps"], [])
                files_disk = dict(files)
                files_disk["tsconfig.json"] = extended_tsconfig
                write_files(root, files_disk)
                cold = client.call("open", root=str(root))
                self.assertEqual(cold["coverage_gaps"], [])
                self.assertEqual(overlay["view"], cold["view"])
                imp = client.call("impact", old=v0, new=overlay["view"], targets=["src.mod.save"])
                ans = {
                    (s["view"], s["owner"]): s["answer"]
                    for s in imp["sites"]
                    if s["kind"] == "call"
                }
                self.assertEqual(ans[overlay["view"], "app.run"], "reaches")

        res_broken = self.compare_scenario(
            "typescript/non_tsconfig_extends_overlay_and_broken_base",
            ["app.ok"],
            gaps=["tsconfig.json"],
        )
        self.assertEqual(res_broken.answers("app.ok"), {})
        self.assertIn("invalid tsconfig", res_broken.bindings[False]["coverage_gaps"][0]["cause"])

    def test_optional_interface_reverse_accessors_promise_union_and_alias_implement(self):
        """Optional interfaces, set-before-get accessors, Promise unions, and alias comments."""
        r = self.compare_scenario(
            "typescript/optional_interface_reverse_accessors_promise_union_and_alias_implement",
            [
                "app.HookImpl.onClose",
                "app.DirectImpl.onClose",
                "app.RevVal.val#2",
                "app.Uploaded.open",
                "app.Local.open",
                "app.ViaAlias.run",
            ],
        )
        obligations = {
            (o["implementation"], o["declaration"], o["check"])
            for o in r.bindings[False]["obligations"]
        }
        self.assertIn(("app.HookImpl.onClose", "app.Hooks.onClose", "conformance"), obligations)
        self.assertIn(("app.DirectImpl.onClose", "app.Hooks.onClose", "compatibility"), obligations)
        self.assertIn(("app.RevVal.val#2", "app.HasVal.val", "potential"), obligations)
        self.assertIn(("app.ViaAlias.run", "app.Alpha.run", "conformance"), obligations)
        self.assertEqual(r.answers("app.HookImpl.onClose", kind="call"), {"app.stop": "covered"})
        self.assertEqual(r.answers("app.DirectImpl.onClose", kind="call"), {"app.stop": "covered"})
        self.assertEqual(r.answers("app.RevVal.val#2", kind="read"), {"app.readVal": "covered"})
        self.assertEqual(
            sorted(
                (s["expression"], s["answer"]) for s in r.sites("app.Uploaded.open", kind="call")
            ),
            [("await getEither(c).open", "reaches"), ("await getOpt().open", "reaches")],
        )
        self.assertEqual(
            sorted((s["expression"], s["answer"]) for s in r.sites("app.Local.open", kind="call")),
            [("await getEither(c).open", "reaches"), ("await getOpt().open", "ruled_out")],
        )

    def test_project_types_named_like_typing_wrappers(self):
        """Project classes Optional<T> and Union<A, B> keep their own members."""
        targets = ["lib.Optional.get", "lib.Union.get", "lib.Foo.get"]
        result = self.compare_scenario("typescript/project_types_named_like_wrappers", targets)
        owners = ["use.optional", "use.either", "use.plain"]
        for target, reached in zip(targets, owners, strict=True):
            self.assert_calls(
                result,
                target,
                [(o, "reaches" if o == reached else "ruled_out") for o in owners],
            )

    def edited(self, name, path, old, new, targets):
        """Compare a checked-in project with a copy in which one text of one file is replaced.

        Args:
            name: Scenario folder below ``typescript/``.
            path: File to edit, relative to that folder.
            old: Text that occurs exactly once in the file.
            new: Its replacement.
            targets: Fully qualified names to query.

        Returns:
            A ``Review`` whose old view is the project as checked in.
        """
        files = load_scenario(f"typescript/{name}")
        self.assertEqual(files[path].count(old), 1)
        return self.compare(files, {path: files[path].replace(old, new)}, targets)

    def test_field_writes_in_every_form(self):
        """A field assigned through a bracket, a cast or a callback keeps both of its types."""
        r = self.edited(
            "field_writes_in_every_form",
            "m.ts",
            'this["other"] =',
            'this["store"] =',
            ["m.A.save", "m.B.save"],
        )
        written = [
            "m.Bracket.run",
            "m.BracketNonNull.run",
            "m.BracketPattern.run",
            "m.AsAny.run",
            "m.AngleAny.run",
            "m.Satisfies.run",
            "m.StaticBlock.run",
            "m.FieldCallback.run",
            "m.Outer.make.Nested.run",
            "m.throughObject",
        ]
        # The callback inside `Nested` must not write the field of `Outer`.
        for old, untouched in ((True, "ruled_out"), (False, "reaches")):
            self.assert_calls(
                r,
                "m.B.save",
                [(owner, "reaches") for owner in written]
                + [("m.Outer.run", "ruled_out"), ("m.Untouched.run", untouched)],
                old=old,
            )
            first = r.answers("m.A.save", old=old, kind="call")
            for owner in [*written[:-1], "m.Outer.run", "m.Untouched.run"]:
                self.assertEqual(first[owner], "reaches", owner)

    def test_writes_through_members_of_this(self):
        """A value written to `this.#box.store` or `this.box.store` counts for its reads."""
        r = self.edited(
            "writes_through_this_members",
            "m.ts",
            "(this.#spare as any)",
            "(this.#box as any)",
            ["stores.A.save", "stores.B.save", "stores.C.save"],
        )
        written = ["Private.run", "PrivateNested.run", "PrivateOfParameter.run", "Public.run"]
        for old, other, third in ((True, "ruled_out", "ruled_out"), (False, "reaches", "unknown")):
            self.assert_calls(
                r,
                "stores.B.save",
                [(f"m.{name}", "reaches") for name in [*written, "Public.make"]]
                + [("m.OtherField.run", other)],
                old=old,
            )
            self.assert_calls(
                r,
                "stores.A.save",
                [
                    # codalu does not infer the members of the object literal `#outer`.
                    ("m.PrivateNested.run", "unknown"),
                    ("m.Private.run", "reaches"),
                    ("m.PrivateOfParameter.run", "reaches"),
                    ("m.Public.run", "reaches"),
                    ("m.Public.make", "reaches"),
                    ("m.OtherField.run", "reaches"),
                ],
                old=old,
            )
            self.assert_calls(
                r,
                "stores.C.save",
                [
                    # `Public.make` is the real caller: its `this` is an object literal.
                    ("m.Public.make", "unknown"),
                    ("m.Private.run", "unknown"),
                    ("m.PrivateNested.run", "unknown"),
                    ("m.Public.run", "unknown"),
                    ("m.PrivateOfParameter.run", "ruled_out"),
                    ("m.OtherField.run", third),
                ],
                old=old,
            )

    def test_this_in_nested_functions(self):
        """`this` of a regular function in a class is unknown, that of an arrow is the class."""
        r = self.edited(
            "this_in_nested_functions",
            "m.ts",
            "run() { [1].forEach(() => this.store.close()); }",
            "run() { [1].forEach(function () { this.store.close(); }); }",
            ["stores.A.close", "stores.B.close"],
        )
        nested = [
            "ObjectMethod.make",
            "ObjectProperty.make",
            "ArrowInObjectMethod.make",
            "Callback.run",
            "NamedFunction.run.inner",
            "Annotated.run",
        ]
        for old in (True, False):
            for target, of_class in (
                ("stores.A.close", "reaches"),
                ("stores.B.close", "ruled_out"),
            ):
                self.assert_calls(
                    r,
                    target,
                    [(f"m.{name}", "unknown") for name in nested]
                    + [
                        ("m.FunctionField.run", of_class),
                        ("m.Arrow.run", of_class if old else "unknown"),
                    ],
                    old=old,
                )

    def test_namespace_constants(self):
        """A constant of a namespace passes on the function it stands for, like one of a file."""
        r = self.edited(
            "namespace_constants",
            "names.ts",
            "export const other = drop;",
            "export const other = store;",
            ["a.save", "a.drop"],
        )
        always = ["Import", "Member", "Chain", "Assigned", "Inner", "Short", "Top"]
        saved = [(f"m.through{name}", "reaches") for name in always]
        hidden = ("m.throughHidden", "reaches")
        for old, save, drop in ((True, "ruled_out", "reaches"), (False, "reaches", "ruled_out")):
            self.assert_calls(r, "a.save", [*saved, ("m.throughOther", save)], old=old)
            self.assert_calls(r, "a.drop", [hidden, ("m.throughOther", drop)], old=old)

    def test_defaults_of_destructured_imports(self):
        """`const { save = backup } = require()` leaves open which of the two a call reaches."""
        r = self.edited(
            "destructured_import_defaults",
            "m.js",
            "const { drop } =",
            "const { drop = backup } =",
            ["a.save", "a.drop", "b.fallback", "b.unrelated"],
        )
        calls = [(f"m.{n}", "unknown") for n in ("direct", "throughRenamed", "dynamic", "nested")]
        for old, drop, fallback in ((True, "reaches", "ruled_out"), (False, "unknown", "unknown")):
            self.assert_calls(r, "a.save", calls, old=old)
            self.assert_calls(r, "a.drop", [("m.withoutDefault", drop)], old=old)
            self.assert_calls(r, "b.fallback", [*calls, ("m.withoutDefault", fallback)], old=old)
            self.assert_calls(r, "b.unrelated", [], old=old)

    def test_a_default_export_beside_aliases_of_globals(self):
        """`module.exports = X` beside `var a = global.a` keeps its answers and takes no time.

        The default export would rewrite `runner.global.a` again and again, each time to a
        longer name. The second part opens the module with 300 more such aliases, which has to
        end within the ten seconds of the worker's request.
        """
        files = load_scenario("typescript/default_export_and_globals")
        edited = files["runner.js"].replace("clearTimeout(this", "clearImmediate(this")
        r = self.compare(
            files,
            {"runner.js": edited},
            ["runner.create"],
            gaps={"runner.js": "alias cycle or lookup budget exhausted"},
        )
        for old in (True, False):
            self.assert_calls(r, "runner.create", [("main.known", "reaches")], old=old)
        files["runner.js"] += "".join(f"var g{n} = global.g{n};\n" for n in range(300))
        with tempfile.TemporaryDirectory() as root, Worker(BINARY, 10) as worker:
            write_files(Path(root), files)
            view = worker.call("open", root=root)["view"]
            sites = worker.call("impact", view=view, targets=["runner.create"])["sites"]
        self.assertIn(("main.known", "reaches"), [(s["owner"], s["answer"]) for s in sites])

    def test_field_writes_outside_the_class(self):
        """A field written through a subclass or a variable keeps the type its class gives it."""
        r = self.edited(
            "field_writes_outside_the_class",
            "box.ts",
            "class Box { store = new A();",
            "class Box { store = new B();",
            ["box.A.save", "box.B.save"],
        )
        of_box = [
            "m.CastInSubclass.run",
            "m.BracketInSubclass.run",
            "m.PlainInSubclass.run",
            "m.Second.runAgain",
            "m.throughImport",
            "m.cast",
            "m.bracket",
            "m.plain",
        ]
        unknown = [("m.Unrelated.run", "unknown"), ("m.onFunction", "unknown")]
        for old, box in ((True, "reaches"), (False, "ruled_out")):
            self.assert_calls(
                r,
                "box.A.save",
                [(owner, box) for owner in of_box]
                + [
                    *unknown,
                    ("m.Redeclared.run", "ruled_out"),
                    ("m.Auto.run", "reaches"),
                    ("m.union", "reaches"),
                    ("m.onClass", "reaches"),
                    ("m.ofOther", box),
                    # codalu does not infer the members of the object literal `local`.
                    ("m.throughPath", "unknown"),
                    ("m.untyped", "unknown"),
                    # A JavaScript subclass does not say whether its base has the field too.
                    ("plain.Own.run", "unknown"),
                    ("plain.Alone.run", "ruled_out"),
                ],
                old=old,
            )
        written = ("Redeclared.run", "Auto.run", "union", "onClass", "throughPath", "untyped")
        for old, other in ((True, "ruled_out"), (False, "reaches")):
            self.assert_calls(
                r,
                "box.B.save",
                [(owner, "reaches") for owner in of_box]
                + [(f"m.{name}", "reaches") for name in written]
                + [
                    *unknown,
                    ("m.ofOther", other),
                    ("plain.Own.run", "reaches"),
                    ("plain.Alone.run", "reaches"),
                ],
                old=old,
            )

    def test_quoted_export_names(self):
        """A quoted import or export name means its value, whichever quotes each file uses."""
        r = self.edited(
            "quoted_export_names",
            "barrel.js",
            "'drop' as save",
            '"save" as save',
            ["a.save", "a.drop"],
        )
        always = [
            ("client.throughBarrel", "reaches"),
            ("client.throughLocal", "reaches"),
            ("client.throughNamespace", "reaches"),
            ("direct.quoted", "reaches"),
            ("direct.other", "ruled_out"),
        ]
        self.assert_calls(r, "a.save", [*always, ("client.swapped", "ruled_out")], old=True)
        self.assert_calls(r, "a.save", [*always, ("client.swapped", "reaches")])
        self.assert_calls(
            r,
            "a.drop",
            [
                ("client.swapped", "reaches"),
                ("client.throughNamespace", "ruled_out"),
                ("direct.other", "reaches"),
            ],
            old=True,
        )

    def test_commonjs_computed_keys_and_shorthand(self):
        """Keys of an export object are code, and `{ save }` passes the import on."""
        r = self.edited(
            "commonjs_computed_keys_and_shorthand",
            "replaced.js",
            "if (process.env.OTHER) exports.save = other;\n",
            "",
            ["a.mk", "a.save", "a.Disk.flush", "a.Tape.flush", "replaced.save"],
        )
        self.assert_calls(r, "a.mk", [("value", "reaches"), ("method", "reaches")])
        self.assert_calls(r, "a.Disk.flush", [("client.viaValue", "reaches")])
        self.assert_calls(r, "a.Tape.flush", [("client.viaValue", "ruled_out")])
        # A second assignment to `exports.save` leaves open which function a client gets.
        for old, own, imported in (
            (True, "unknown", "unknown"),
            (False, "reaches", "ruled_out"),
        ):
            self.assert_calls(
                r,
                "a.save",
                [
                    ("client.viaShorthand", "reaches"),
                    ("client.viaAssigned", "reaches"),
                    ("client.viaReplaced", imported),
                ],
                old=old,
            )
            self.assertEqual(
                r.answers("replaced.save", old=old, kind="call")["client.viaReplaced"], own
            )

    def test_commonjs_exports_replaced_later(self):
        """An imported name exported as itself and then replaced leaves open what a client gets."""
        r = self.edited(
            "commonjs_exports_replaced_later",
            "by_function.js",
            "if (process.env.X) exports.save = function () { return 2; };\n",
            "",
            [
                "a.save",
                "by_function.save",
                "by_arrow_first.save",
                "es_import.save",
                "a.Foo.run",
                "by_class.Foo.run",
                "a.Disk.flush",
                "a.Tape.flush",
            ],
        )
        for old, by_function in ((True, "unknown"), (False, "reaches")):
            self.assert_calls(
                r,
                "a.save",
                [
                    ("by_function.inside", by_function),
                    ("client.viaFunction", by_function),
                    ("client.viaArrow", "unknown"),
                    ("client.viaEsImport", "unknown"),
                    ("client.keptFunction", "reaches"),
                ],
                old=old,
            )
        replaced = r.answers("by_function.save", old=True, kind="call")
        self.assertEqual(replaced["by_function.inside"], "unknown")
        self.assertEqual(replaced["client.viaFunction"], "unknown")
        self.assertEqual(replaced["client.keptFunction"], "ruled_out")
        for target, caller in (
            ("by_arrow_first.save", "client.viaArrow"),
            ("es_import.save", "client.viaEsImport"),
        ):
            answers = r.answers(target, kind="call")
            self.assertEqual(answers[caller], "unknown")
            self.assertEqual(answers["client.keptFunction"], "ruled_out")
        for target, kept in (("a.Foo.run", "reaches"), ("by_class.Foo.run", "ruled_out")):
            self.assert_calls(
                r, target, [("client.viaClass", "unknown"), ("client.keptClass", kept)]
            )
        for target, inside, kept in (
            ("a.Disk.flush", "unknown", "reaches"),
            ("a.Tape.flush", "reaches", "ruled_out"),
        ):
            self.assert_calls(
                r,
                target,
                [
                    ("by_value.inside", inside),
                    ("client.viaValue", "unknown"),
                    ("client.keptValue", kept),
                ],
            )

    def test_property_writes_through_wrappers_and_patterns(self):
        """Setters run for wrapped operands, loop targets and destructuring targets."""
        r = self.edited(
            "property_writes_through_wrappers_and_patterns",
            "m.ts",
            "[o.count = b.count]",
            "[b.count = o.count]",
            ["m.Box.count", "m.Box.count#2"],
        )
        updates = [f"m.{name}" for name in ("plain", "nonNull", "cast", "nested", "bracket")]
        writes = [
            f"m.{name}"
            for name in ("forOf", "forIn", "objectPattern", "arrayPattern", "restPattern")
        ]
        kinds = ("read", "write", "delete")
        for old, read, written in ((True, "reaches", "ruled_out"), (False, "ruled_out", "reaches")):
            self.assert_calls(
                r,
                "m.Box.count#2",
                [(owner, "reaches") for owner in updates + writes] + [("m.onlyReads", written)],
                old=old,
                kinds=kinds,
            )
            self.assert_calls(
                r,
                "m.Box.count",
                [(owner, "reaches") for owner in updates] + [("m.onlyReads", read)],
                old=old,
                kinds=kinds,
            )

    def test_names_declared_without_a_value(self):
        """A caught, looped or bare name hides the outer variable, and its type is unknown."""
        r = self.edited(
            "names_declared_without_a_value",
            "m.ts",
            "{ let e; e.run(); }",
            "{ let e = new Foo(); e.run(); }",
            ["m.Foo.run", "m.Other.run", "legacy.helper"],
        )
        hidden = [(f"m.{name}", "unknown") for name in ("caughtPattern", "keys", "counted")]
        for old, foo, other in ((True, "unknown", "unknown"), (False, "reaches", "ruled_out")):
            self.assert_calls(
                r,
                "m.Foo.run",
                [
                    *hidden,
                    ("m.caught", "ruled_out"),
                    ("m.caught", "unknown"),
                    ("m.reused", "unknown"),
                    ("m.declared", foo),
                    ("m.assigned", "reaches"),
                    ("m.parameter", "ruled_out"),
                ],
                old=old,
            )
            self.assert_calls(
                r,
                "m.Other.run",
                [
                    *hidden,
                    ("m.caught", "reaches"),
                    ("m.caught", "unknown"),
                    ("m.reused", "reaches"),
                    ("m.declared", other),
                    ("m.assigned", "ruled_out"),
                    ("m.parameter", "reaches"),
                ],
                old=old,
            )
        # `var helper;` beside `function helper` and a later `var chosen = helper` add nothing.
        self.assert_calls(
            r,
            "legacy.helper",
            [("legacy.viaFunction", "reaches"), ("legacy.viaAlias", "reaches")],
        )

    def test_code_in_class_keys_decorators_and_tags(self):
        """Computed class keys, wrapped decorators and unusual JSX tags use what they name."""
        r = self.edited(
            "code_in_class_keys_decorators_and_tags",
            "keys.ts",
            "class Field { [makeKey()]",
            "class Field { [String()]",
            [
                "keys.makeKey",
                "tools.factory",
                "tools.mk",
                "tools.plain",
                "tags._Button",
                "tags.$Card",
                "tags.Élan",
                "tags.button",
                "tags.path",
                "lookups.Foo.run",
            ],
        )
        # `Shadow` and `Auto` have a method `makeKey`, which their own keys do not see.
        for old, count in ((True, 5), (False, 4)):
            self.assert_calls(
                r,
                "keys.makeKey",
                [("keys", "reaches")] * count + [("keys.make", "reaches")],
                old=old,
            )
        self.assert_calls(r, "tools.factory", [("decorators", "reaches")])
        self.assert_calls(r, "tools.mk", [("decorators", "reaches")] * 2)
        self.assert_calls(r, "tools.plain", [("decorators", "reaches")], kinds=("call", "decorate"))
        tags = {
            "tags._Button": [("tags", "reaches"), ("tags.underscore", "reaches")],
            "tags.$Card": [("tags.dollar", "reaches")],
            "tags.Élan": [("tags.accented", "reaches")],
            "tags.button": [],
            "tags.path": [],
        }
        for target, expected in tags.items():
            self.assert_calls(r, target, expected, kinds=("reference",))
        self.assert_calls(r, "lookups.Foo.run", [("lookups.literal", "reaches")])

    def test_dynamic_callee_lint(self):
        """A call through a dynamic key is reported like a read through one."""
        files = load_scenario("typescript/code_in_class_keys_decorators_and_tags")
        source = files["lookups.ts"]
        r = self.compare({"lookups.ts": source}, {"lookups.ts": source + "\n"}, [])
        starts = [
            d["start"]
            for d in r.lint["diagnostics"]
            if (d["kind"], d.get("message")) == ("dynamic_lookup", "computed member name")
        ]
        self.assertCountEqual(
            starts,
            [
                source.index("f[k]();"),
                source.index("f?.[k]"),
                source.index("f[k])()"),
                source.index("f[k]; }"),
            ],
        )

    def test_generic_method_signature(self):
        """A method's type parameter wins over a class of the same name."""
        r = self.edited(
            "generic_method_signature",
            "m.ts",
            "Unbounded { each<T>(",
            "Unbounded { each<T extends Real>(",
            ["m.Real.go", "m.T.go"],
        )
        generic = ["m.method", "m.property", "m.literal"]
        for old, real, same_name in (
            (True, "unknown", "unknown"),
            (False, "reaches", "ruled_out"),
        ):
            self.assert_calls(
                r,
                "m.Real.go",
                [(owner, "reaches") for owner in generic]
                + [("m.unbounded", real), ("m.notGeneric", "ruled_out")],
                old=old,
            )
            self.assert_calls(
                r,
                "m.T.go",
                [(owner, "ruled_out") for owner in generic]
                + [("m.unbounded", same_name), ("m.notGeneric", "reaches")],
                old=old,
            )
