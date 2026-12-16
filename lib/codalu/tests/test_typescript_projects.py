"""TypeScript review scenarios. All projects live outside any application checkout."""

from scenario import Scenario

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
            {i for i, d in result.obligations() if d == "app.Drawable.draw"},
            {"app.Ball.draw", "app.Blue.draw"},
        )
        for name in ("Blue", "Ball"):
            self.assert_calls(result, f"app.{name}.draw", [("app.render", "covered")])
        self.assert_calls(result, "app.Other.draw", [("app.render", "ruled_out")])

    def test_storage(self):
        """The declared type of a field, result or array creates a witness."""
        source = """interface Drawable { draw(): void }
class Ball { draw(): void {} }
class Gallery {
    picture: Drawable;
    constructor(x: Ball) { this.picture=x }
}
function make(): Drawable { return new Ball() }
function save() {
    const items: Drawable[] = [new Ball()]
    items.push(new Ball())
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
            ["app.Gallery.constructor", "app.make", "app.save", "app.save"],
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
                ("drawing.mapAll", "unknown"),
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
