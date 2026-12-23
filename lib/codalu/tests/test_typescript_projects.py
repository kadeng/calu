"""TypeScript review scenarios using synthetic checkouts in temporary directories.

Each comparison writes fixture files into a temporary directory and runs four
local ``codalu`` workers without compiling or executing TypeScript. One test also
runs a worker of its own on a second temporary directory.
"""

import tempfile
from pathlib import Path

from scenario import BINARY, Scenario, Worker, write_files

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
