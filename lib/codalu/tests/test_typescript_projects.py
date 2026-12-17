"""TypeScript review scenarios using synthetic checkouts in temporary directories.

Each test writes fixture files into a temporary directory and runs four local
``codalu`` workers without compiling or executing TypeScript.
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
    """Check structural dispatch, code run at import time and TypeScript syntax."""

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
        result = self.drawing("""
function abstract(x: Shape) { x.draw() }
function exact(x: Circle) { x.draw() }
function narrow(x: Shape) { if (x instanceof Circle) x.draw() }
function unchecked(x: any) { x.draw() }
function optional(x: Square | null) { x?.draw() }
function union(x: Circle | Square) { x.draw() }
function callOptional(x: Circle) { x.draw?.() }
function bracket(x: Circle) { x["draw"]() }
function constructed() { new Circle().draw() }
""")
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
        source = """interface Drawable {
    /** Draw on this canvas. */
    draw(): void
}
interface Colored extends Drawable { color(): string }
class Ball { draw() {} color() { return "red" } }
class Blue extends Ball { draw() {} }
class Other { draw() {} }
function render(x: Drawable) { x.draw() }
function relay(y: Colored) { render(y) }
function run() { relay(new Ball()) }
"""
        result = self.compare(
            {"app.ts": source},
            {"app.ts": source.replace("this canvas", "the current canvas")},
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
        files = {
            "local.ts": "export function save() {}",
            "remote.ts": "export function save() {}",
            "facade.ts": 'export { save as send } from "./local.js"',
            "app.ts": (
                'import { send as publish } from "./facade.js"\nexport function run() { publish() }'
            ),
        }
        result = self.compare(
            files,
            {"facade.ts": files["facade.ts"].replace("local", "remote")},
            ["local.save", "remote.save"],
        )
        self.assertTrue({"local.save", "remote.save"}.issubset(result.diff["candidates"]))
        for old, target in [(True, "local.save"), (False, "remote.save")]:
            self.assert_calls(result, target, [("app.run", "reaches")], old=old)

    def test_module_forms(self):
        """Follow named, default and namespace imports and retain nested calls."""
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
        """An edit adding the only use must survive a parser failure in either version."""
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
        tsconfig_old = """{
            // JSONC comment and trailing comma must parse cleanly without YAML gaps
            "compilerOptions": {
                "baseUrl": ".",
                "paths": {
                    "@/*": ["src/*"],
                    "@utils": ["src/utils/index.ts"],
                },
            },
        }
        """
        tsconfig_new = tsconfig_old.replace('["src/*"]', '["alt/*"]')
        files = {
            "tsconfig.json": tsconfig_old,
            "src/storage.ts": "export function save(x: string): void {}",
            "alt/storage.ts": "export function save(x: string): void {}",
            "src/utils/index.ts": "export function fmt(x: string): string { return x }",
            "src/app.ts": (
                'import { save as persist } from "@/storage"\n'
                'import { fmt } from "@utils"\n'
                'export function run(v: string): void { persist(fmt(v)) }\n'
            ),
        }
        result = self.compare(
            files,
            {"tsconfig.json": tsconfig_new},
            ["src.storage.save", "alt.storage.save", "src.utils.index.fmt"],
        )
        self.assert_calls(result, "src.storage.save", [("src.app.run", "reaches")], old=True)
        self.assert_calls(result, "src.storage.save", [("src.app.run", "ruled_out")], old=False)
        self.assert_calls(result, "alt.storage.save", [("src.app.run", "ruled_out")], old=True)
        self.assert_calls(result, "alt.storage.save", [("src.app.run", "reaches")], old=False)
        self.assert_calls(result, "src.utils.index.fmt", [("src.app.run", "reaches")], old=False)

    def test_tsconfig_invalid_fallback(self):
        """A broken tsconfig reports a gap while relative imports still resolve."""
        files = {
            "tsconfig.json": "{ invalid json",
            "local.ts": "export function save(): void {}",
            "app.ts": 'import { save } from "./local"\nexport function run(): void { save() }\n',
        }
        result = self.compare(
            files,
            {"local.ts": "export function save(): void { return }"},
            ["local.save"],
            gaps=["tsconfig.json"],
        )
        self.assert_calls(result, "local.save", [("app.run", "reaches")])

    def test_structural_type_alias_and_property_signatures(self):
        """Object-type aliases, intersections, function properties and optional members."""
        source = """export type Drawable = {
    /** Draw onto a canvas. */
    draw: (canvas: string[]) => void;
    readonly width: number;
    label?: string;
}
export type ColoredDrawable = Drawable & {
    color(): string;
}
export class Card {
    width: number = 10;
    draw(canvas: string[]): void {}
}
export class PaintedCard {
    get width(): number { return 5 }
    draw(canvas: string[]): void {}
    color(): string { return "red" }
}
export class BrokenCard {
    draw(canvas: string[]): void {}
}
export function render(d: Drawable): void { d.draw([]) }
export function renderColored(d: ColoredDrawable): void { d.draw([]) }
"""
        edited = source.replace(
            "draw(canvas: string[]): void {}\n}",
            "draw(canvas: string[], extra: number): void {}\n}",
            1,
        )
        result = self.compare(
            {"app.ts": source},
            {"app.ts": edited},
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
        source = """export interface Drawable { draw(): void }
// codalu: implements Drawable
export class Banner {
    draw(): void {}
}
export class Badge { // codalu: implements Drawable
    draw(): void {}
}
/*
 * codalu: implements Drawable
 */
export class Ribbon {
    draw(): void {}
}
export function render(d: Drawable): void { d.draw() }
"""
        result = self.compare(
            {"app.ts": source},
            {"app.ts": source.replace("draw(): void {}", "renderSelf(): void {}", 1)},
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
        source = """class Local { open(): void {} }
class Remote { open(): void {} }
function shortFn(): void {}
function longFn(): void {}
export function inCallback(items: number[]): void {
    let t = new Local()
    items.forEach(() => { t = new Remote() })
    t.open()
}
export function inForOf(items: number[]): void {
    let t = new Local()
    for (const _ of items) { t = new Remote() }
    t.open()
}
export function innerShadow(items: number[]): void {
    let t = new Local()
    items.forEach(() => { let t = new Remote(); return t })
    t.open()
}
export let active = new Local()
export function swapActive(): void { active = new Remote() }
export function readActive(): void { active.open() }
export let calc = shortFn
export function swapCalc(): void { calc = longFn }
export function runCalc(): void { calc() }
"""
        edited = source.replace(
            "Remote { open(): void {} }", "Remote { open(): void { return } }"
        )
        result = self.compare(
            {"app.ts": source},
            {"app.ts": edited},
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
        files = {
            "other.ts": "export function run(): void {}",
            "mid.ts": """function run(): void {}
export { run } from "./other"
export function callLocal(): void { run() }
""",
            "app.ts": """import { run } from "./mid"
export function callPublic(): void { run() }
""",
        }
        result = self.compare(
            files,
            {"other.ts": "export function run(): void { return }"},
            ["mid.run", "other.run"],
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
        files = {
            "base.ts": "export function save(): void {}",
            "left.ts": 'export * from "./base"',
            "right.ts": 'export * from "./base"',
            "cycle_a.ts": 'export * from "./base"\nexport * from "./cycle_b"',
            "cycle_b.ts": 'export * from "./cycle_a"',
            "diamond.ts": 'export * from "./left"\nexport * from "./right"',
            "clash_a.ts": "export function clash(): void {}",
            "clash_b.ts": "export function clash(): void {}",
            "clash_barrel.ts": 'export * from "./clash_a"\nexport * from "./clash_b"',
            "app.ts": """import { save } from "./diamond"
import * as cyc from "./cycle_b"
export function useAll(): void { save(); cyc.save() }
""",
        }
        result = self.compare(
            files,
            {"base.ts": "export function save(): void { return }"},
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
        files_alias = {
            "tsconfig.json": '{"compilerOptions":{"paths":{"@/*":["src/*"]}}}',
            "src/mod.ts": "export function present(): void {}",
            "barrel.ts": (
                'export { present } from "@/mod"\n'
                'export { missing } from "@/mod"\n'
                'export { nope } from "@/absent"\n'
                'export { External } from "react"\n'
            ),
            "app.ts": 'import { present } from "./barrel"\nexport function run() { present() }',
        }
        res_alias = self.compare(
            files_alias,
            {"src/mod.ts": "export function present(): void { return }"},
            ["src.mod.present"],
            gaps=["barrel.ts"],
        )
        self.assert_calls(res_alias, "src.mod.present", [("app.run", "reaches")])
        causes = [g["cause"] for g in res_alias.bindings[False]["coverage_gaps"]]
        self.assertTrue(any("@/mod.missing" in c for c in causes))
        self.assertTrue(any("@/absent.nope" in c for c in causes))
        self.assertFalse(any("react" in c for c in causes))

        files_ext = {
            "tsconfig.json": '{"extends": "./missing.base.json", "compilerOptions": {}}',
            "local.ts": "export function save(): void {}",
            "app.ts": 'import { save } from "./local"\nexport function run(): void { save() }',
        }
        res_ext = self.compare(
            files_ext,
            {"local.ts": "export function save(): void { return }"},
            ["local.save"],
            gaps=["tsconfig.json"],
        )
        self.assert_calls(res_ext, "local.save", [("app.run", "reaches")])

    def test_generalized_codalu_implements_comments(self):
        """Support single-line JSDoc, starless blocks, tabs, generics, and multiline export."""
        source = """export interface Alpha { run(): void }
export interface Gen<T> { get(k: T): void }
export interface Multi<K, V> { put(k: K, v: V): void }

/** codalu: implements Alpha */
export class OneLineDoc { run(): void {} }

/*
  codalu: implements Alpha;
*/
export class StarlessBlock { run(): void {} }

// codalu: implements	Gen<string>, Multi<string, number>;
export
class MultilineGeneric {
    get(k: string): void {}
    put(k: string, v: number): void {}
}
"""
        result = self.compare(
            {"app.ts": source},
            {"app.ts": source.replace("run(): void {}", "run(): void { return }", 1)},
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
                overlay = client.call(
                    "view", base=v0, files={"tsconfig.json": extended_tsconfig}
                )
                self.assertEqual(overlay["coverage_gaps"], [])
                files_disk = dict(files)
                files_disk["tsconfig.json"] = extended_tsconfig
                write_files(root, files_disk)
                cold = client.call("open", root=str(root))
                self.assertEqual(cold["coverage_gaps"], [])
                self.assertEqual(overlay["view"], cold["view"])
                imp = client.call(
                    "impact", old=v0, new=overlay["view"], targets=["src.mod.save"]
                )
                ans = {
                    (s["view"], s["owner"]): s["answer"]
                    for s in imp["sites"]
                    if s["kind"] == "call"
                }
                self.assertEqual(ans[overlay["view"], "app.run"], "reaches")

        broken_files = {
            "tsconfig.json": '{"extends": "./bad_base.json"}',
            "bad_base.json": "{broken",
            "app.ts": "export function ok(): void {}",
        }
        res_broken = self.compare(
            broken_files,
            {"app.ts": "export function ok(): void { return }"},
            ["app.ok"],
            gaps=["tsconfig.json"],
        )
        self.assertEqual(res_broken.answers("app.ok"), {})
        self.assertIn("invalid tsconfig", res_broken.bindings[False]["coverage_gaps"][0]["cause"])

    def test_optional_interface_reverse_accessors_promise_union_and_alias_implement(self):
        """Optional interfaces, set-before-get accessors, Promise unions, and alias comments."""
        source = """export interface Hooks { onClose?(): void }
// codalu: implements Hooks
export class HookImpl { onClose(): void {} }
export class DirectImpl { onClose(): void {} }
export function stop(h: Hooks): void { h.onClose?.() }
export function boot(): void { stop(new DirectImpl()) }

export interface HasVal { val: number }
export class RevVal {
    set val(_v: number) {}
    get val(): number { return 1 }
}
export function readVal(h: HasVal): number { return h.val }

export class Uploaded { open(): void {} }
export class Local { open(): void {} }
async function getOpt(): Promise<Uploaded | null> { return new Uploaded() }
async function getEither(c: boolean): Promise<Uploaded | Local> {
    return c ? new Uploaded() : new Local()
}
export async function usePromises(c: boolean): Promise<void> {
    (await getOpt())?.open();
    (await getEither(c)).open();
}

export interface Alpha { run(): void }
export type AlphaAlias = Alpha
// codalu: implements AlphaAlias
export class ViaAlias { run(): void {} }
"""
        r = self.compare(
            {"app.ts": source},
            {"app.ts": source.replace("return 1", "return 2")},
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
        self.assertIn(
            ("app.DirectImpl.onClose", "app.Hooks.onClose", "compatibility"), obligations
        )
        self.assertIn(("app.RevVal.val#2", "app.HasVal.val", "potential"), obligations)
        self.assertIn(("app.ViaAlias.run", "app.Alpha.run", "conformance"), obligations)
        self.assertEqual(r.answers("app.HookImpl.onClose", kind="call"), {"app.stop": "covered"})
        self.assertEqual(
            r.answers("app.DirectImpl.onClose", kind="call"), {"app.stop": "covered"}
        )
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
