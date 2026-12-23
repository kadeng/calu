"""TypeScript and JavaScript programs for isolated, two-view review tests.

Scenario writes each fixture in a temporary checkout and starts codalu in four
indexing modes. The worker only parses these files. No package manager, compiler
or JavaScript runtime runs in these tests.
"""

from scenario import Scenario


class ModuleBoundaries(Scenario):
    """Track which function a name picks, including module initialization."""

    def test_side_effect_import(self):
        """A side-effect-only import runs the module. A type-only import doesn't."""
        review = self.compare_scenario("typescript/side_effect_import", ["register"])
        for old in (True, False):
            self.assertEqual(review.answers("register", old=old), {"app": "reaches"})

    def test_alias_import_without_invocation(self):
        """A misleading alias can matter before anyone actually calls it."""
        review = self.compare_scenario("typescript/alias_import_without_invocation", ["log.record"])
        self.assertEqual(review.answers("log.record"), {"boot": "reaches"})
        self.assertEqual(review.sites("log.record")[0]["kind"], "import")

    def test_homonyms(self):
        """Two imports spell a call identically but resolve to different declarations."""
        review = self.compare_scenario("typescript/homonyms", ["disk.open", "memory.open"])
        self.assert_calls(
            review, "disk.open", [("prod.prod", "reaches"), ("demo.demo", "ruled_out")]
        )
        self.assert_calls(
            review, "memory.open", [("prod.prod", "ruled_out"), ("demo.demo", "reaches")]
        )

    def test_barrel_in_parent_directory(self):
        """Resolve a renamed import through a star export across sibling folders."""
        review = self.compare_scenario(
            "typescript/barrel_in_parent_directory", ["lib.log.flush"], inspect=["src.sync.sync"]
        )
        self.assert_calls(review, "lib.log.flush", [("src.sync.sync", "reaches")])
        results = review.callees["src.sync.sync"]["callees"]
        self.assertIn("lib.log.flush", {d["id"] for c in results for d in c["definitions"]})

    def test_namespace_reexport(self):
        """An alias for a namespace survives a second export boundary."""
        review = self.compare_scenario("typescript/namespace_reexport", ["csv.parse"])
        self.assert_calls(review, "csv.parse", [("job.read", "reaches")])

    def test_default_reexport(self):
        """A default export can have three different names along an import chain."""
        review = self.compare_scenario("typescript/default_reexport", ["format.render"])
        self.assert_calls(review, "format.render", [("app.caption", "reaches")])

    def test_value_export_rebinding(self):
        """Changing just a const alias moves the call to a different endpoint."""
        files = {
            "api.ts": """export function short() { return 1 }
export function long() { return 2 }
export const calculate = short
""",
            "ui.ts": (
                'import { calculate } from "./api"\nexport function quote() { return calculate() }'
            ),
        }
        review = self.compare(
            files,
            {"api.ts": files["api.ts"].replace("= short", "= long")},
            ["api.short", "api.long"],
        )
        self.assertTrue({"api.short", "api.long"}.issubset(review.diff["candidates"]))
        for old, target in ((True, "api.short"), (False, "api.long")):
            self.assertIn(
                ("ui.quote", "reaches"), review.answers(target, old=old, kind="call").items()
            )

    def test_esm_extension_mapping(self):
        """Node-style .mjs specifiers can refer to .mts sources."""
        files = {
            "module.mts": "export function probe() { return 1 }",
            "run.mts": (
                'import { probe } from "./module.mjs"\nexport function run() { return probe() }'
            ),
        }
        review = self.compare(
            files, {"module.mts": files["module.mts"].replace("1", "2")}, ["module.probe"]
        )
        self.assert_calls(review, "module.probe", [("run.run", "reaches")])

    def test_mixed_javascript_and_typescript(self):
        """A JavaScript closure can capture an imported TypeScript function."""
        files = {
            "ids.ts": "export function key(name:string) { return name }",
            "rows.js": """import { key as getKey } from "./ids.js"
export function index(rows) { return rows.map(row => getKey(row.name)) }
""",
        }
        review = self.compare(
            files,
            {"ids.ts": files["ids.ts"].replace("return name", "return name.trim()")},
            ["ids.key"],
        )
        self.assert_calls(review, "ids.key", [("rows.index", "reaches")])

    def test_unfinished_barrel(self):
        """Keep an unchanged caller visible when the intermediate re-export stops parsing."""
        review = self.compare_scenario(
            "typescript/unfinished_barrel", ["image.resize"], gaps=["public.ts"]
        )
        self.assertEqual(
            review.answers("image.resize", old=True, kind="call"), {"app.layout": "reaches"}
        )
        self.assertIn(
            ("app.layout", "unknown"), review.answers("image.resize", kind="call").items()
        )
        self.assertIn(("public", "unknown"), review.answers("image.resize").items())

    def test_repaired_tsx(self):
        """A broken JSX expression contributes a raw hit until the component parses again."""
        broken = """import { price } from "./price"
export function Row() { return <span>{price(
"""
        files = {"price.ts": "export function price() { return 3 }", "row.tsx": broken}
        review = self.compare(
            files, {"row.tsx": broken + ")}</span> }"}, ["price.price"], gaps=["row.tsx"]
        )
        hits = review.sites("price.price", old=True)
        self.assertTrue(
            any(s["line"] == 2 and s["answer"] == "unknown" and s["owner"] == "row" for s in hits)
        )
        self.assert_calls(review, "price.price", [("row.Row", "reaches")])

    def test_judgement_scope(self):
        """Resolve through declarations in the analysis scope and filter their own callers."""
        review = self.compare_scenario(
            "typescript/judgement_scope",
            ["lib.store.close"],
            settings={"analysis": ["lib", "src"], "judgement": ["src"]},
        )
        self.assert_calls(review, "lib.store.close", [("src.ui.quit", "reaches")])

    def test_direct_one_hop(self):
        """An edit identifies only the next user, even if that user is dead code."""
        review = self.compare_scenario(
            "typescript/direct_one_hop", ["writer.publish"], inspect=["main.run"]
        )
        self.assertEqual(review.answers("writer.publish"), {"facade.relay": "reaches"})
        self.assertEqual(
            {d["id"] for c in review.callees["main.run"]["callees"] for d in c["definitions"]},
            {"facade.relay"},
        )


class FieldNames(Scenario):
    """Tell a field from a method of the same name in another class."""

    def test_field_named_like_a_method(self):
        """A field with a plain value isn't the method of its name. A callable one may be."""
        target = "shapes.Row.line"
        review = self.compare_scenario("typescript/field_named_like_a_method", [target])
        for old in (True, False):
            self.assert_calls(
                review,
                target,
                [
                    ("users.theMethod", "reaches"),
                    ("users.aNumber", "ruled_out"),
                    ("users.aText", "ruled_out"),
                    ("users.aParameterProperty", "ruled_out"),
                    ("users.aNumberOrAFunction", "unknown"),
                    ("users.anything", "unknown"),
                    ("users.aLibraryType", "unknown"),
                ],
                old=old,
                kinds=("call", "read", "write"),
            )


class ContractEdges(Scenario):
    """Look for obligations in both directions across edits to related modules."""

    def test_base_class_swap(self):
        """A subclass can change the meaning of a call without overriding the method."""
        a, b = "writers.Memory.save", "writers.Network.save"
        review = self.compare_scenario("typescript/base_class_swap", [a, b])
        self.assertTrue({a, b}.issubset(review.diff["candidates"]))
        self.assertTrue(any(d["old"] == a and d["new"] == b for d in review.diff["bindings"]))
        for old, first, second in [(True, a, b), (False, b, a)]:
            self.assert_calls(review, first, [("app.commit", "reaches")], old=old)
            self.assert_calls(review, second, [("app.commit", "ruled_out")], old=old)

    def test_parameter_tightening(self):
        """Changing only a parameter can bind a provider and every overriding subclass."""
        decl = "ports.Flushable.flush"
        providers = ("devices.Buffer.flush", "devices.Ring.flush")
        review = self.compare_scenario(
            "typescript/parameter_tightening", [*providers, "devices.Idle.flush", decl]
        )
        self.assertEqual(
            {(o["implementation"], o["declaration"]) for o in review.diff["added_obligations"]},
            {(p, decl) for p in providers},
        )
        for p in providers:
            self.assert_calls(review, p, [("ports.finish", "unknown")], old=True)
            self.assert_calls(review, p, [("ports.finish", "covered")])
        self.assert_calls(review, "devices.Idle.flush", [("ports.finish", "covered")])

    def test_unknown_hand_over(self):
        """A structural match starts potential and upgrades on direct hand-over."""
        source = """interface Port { send(): void }
class Pipe { send() {} }
function submit(p: Port) { p.send() }
function fromPlugin(v: any) { submit(v) }
"""
        review = self.compare(
            {"net.ts": source},
            {"net.ts": source.replace("submit(v)", "submit(new Pipe())")},
            ["net.Pipe.send"],
        )
        self.assert_calls(review, "net.Pipe.send", [("net.submit", "covered")], old=True)
        self.assert_calls(review, "net.Pipe.send", [("net.submit", "covered")])
        for old, expected_check in [(True, "potential"), (False, "compatibility")]:
            (ob,) = review.bindings[old]["obligations"]
            self.assertEqual(ob["check"], expected_check)

    def test_one_witness_survives(self):
        """A hand-over in another file keeps the obligation after one call is deleted."""
        target = "sink.Line.close"
        review = self.compare_scenario("typescript/one_witness_survives", [target])
        self.assertFalse(review.diff["removed_obligations"])
        self.assertFalse(review.diff["added_obligations"])
        for old, paths in [(True, ["first.ts", "second.ts"]), (False, ["second.ts"])]:
            rows = review.bindings[old]["obligations"]
            self.assertEqual(len(rows), 1)
            self.assertCountEqual([w["location"]["path"] for w in rows[0]["witnesses"]], paths)
            self.assert_calls(review, target, [("sink.end", "covered")], old=old)

    def test_last_witness_removed(self):
        """Removing the last hand-over drops compatibility and leaves a potential obligation."""
        source = """interface Renderer { paint():void }
class Canvas { paint() {} }
function draw(r:Renderer) { r.paint() }
function show() { draw(new Canvas()) }
"""
        target = "view.Canvas.paint"
        review = self.compare(
            {"view.ts": source}, {"view.ts": source.replace("draw(new Canvas())", "")}, [target]
        )
        self.assertEqual(
            [(o["implementation"], o["declaration"]) for o in review.diff["removed_obligations"]],
            [(target, "view.Renderer.paint")],
        )
        self.assert_calls(review, target, [("view.draw", "covered")], old=True)
        self.assert_calls(review, target, [("view.draw", "covered")])
        (after_ob,) = review.bindings[False]["obligations"]
        self.assertEqual(after_ob["check"], "potential")

    def test_class_implements_via_inherited_method(self):
        """A derived class can promise an interface using a method inherited unchanged."""
        source = """interface Closeable { close(): void }
class Parent { close() {} }
class Child extends Parent implements Closeable {}
function shutdown(x:Closeable) { x.close() }
"""
        target = "app.Parent.close"
        review = self.compare(
            {"app.ts": source},
            {"app.ts": source.replace("close(): void", "close(): boolean")},
            [target, "app.Closeable.close"],
        )
        self.assertIn((target, "app.Closeable.close"), review.obligations())
        self.assert_calls(review, target, [("app.shutdown", "covered")])

    def test_super_and_subclasses(self):
        """A base-class call has an obligation. A super call reaches its base directly."""
        source = """class Writer { write() { return 0 } }
class Cache extends Writer { write() { return super.write()+1 } }
class Backup extends Writer { write() { return 2 } }
function flush(w: Writer) { return w.write() }
"""
        parent, child = "io.Writer.write", "io.Cache.write"
        review = self.compare(
            {"io.ts": source}, {"io.ts": source.replace("return 0", "return 5")}, [parent, child]
        )
        self.assert_calls(review, parent, [("io.Cache.write", "reaches"), ("io.flush", "reaches")])
        self.assert_calls(review, child, [("io.Cache.write", "ruled_out"), ("io.flush", "covered")])
        self.assertEqual(
            {i for i, d in review.obligations() if d == parent}, {child, "io.Backup.write"}
        )

    def test_overload_body_only(self):
        """An implementation edit keeps spread calls bound to the entire method group."""
        source = """class Parser {
    read(value:number): number;
    read(value:string, base:number): number;
    read(value:string|number, base=10) {
        return typeof value==="number" ? value : parseInt(value, base)
    }
}
function one(p:Parser) { return p.read(3) }
function two(p:Parser,args:[string,number]) { return p.read(...args) }
"""
        target = "numbers.Parser.read"
        review = self.compare(
            {"numbers.ts": source},
            {"numbers.ts": source.replace("base=10", "base=16")},
            [target],
            outline=["numbers.ts"],
        )
        self.assertEqual(review.diff["candidates"], [target])
        self.assert_calls(review, target, [("numbers.one", "reaches"), ("numbers.two", "reaches")])
        group = next(
            u for u in review.outlines["numbers.ts"]["units"] if u["name"] == "Parser.read"
        )
        self.assertEqual(len(group["overloads"]), 2)

    def test_constructor_overrides(self):
        """Explicit constructor signatures need no inheritance obligation."""
        source = """class Parent { constructor() {} }
class Child extends Parent { constructor(label:string) { super() } }
function init() { new Parent() }
function named() { new Child("red") }
"""
        parent, child = "init.Parent.constructor", "init.Child.constructor"
        review = self.compare(
            {"init.ts": source},
            {"init.ts": source.replace("label:string", "label?:string")},
            [parent, child],
        )
        self.assertNotIn((child, parent), review.obligations())
        self.assertIn(("init.Child.constructor", "reaches"), review.answers(parent).items())
        self.assertIn(("init.init", "reaches"), review.answers(parent).items())
        self.assertIn(("init.named", "reaches"), review.answers(child).items())
        self.assertNotIn(
            "init.init", {s["owner"] for s in review.sites(child) if s["answer"] != "ruled_out"}
        )

    def test_polymorphic_constructor(self):
        """Constructing through typeof Base may also instantiate a subclass."""
        source = """class Base { constructor() {} }
class Variant extends Base { constructor() { super() } }
function create(Type: typeof Base) { return new Type() }
function select() { return create(Variant) }
"""
        base, variant = "factory.Base.constructor", "factory.Variant.constructor"
        review = self.compare(
            {"factory.ts": source},
            {"factory.ts": source.replace("super()", "super(); return")},
            [base, variant],
        )
        self.assertEqual(review.answers(base, kind="construct")["factory.create"], "reaches")
        self.assertEqual(review.answers(variant, kind="construct")["factory.create"], "unknown")
        self.assertNotIn((variant, base), review.obligations())

    def test_undocumented_interface_selectors(self):
        """A weak interface selects instantiations, class references and typed value transfers."""
        source = """interface Job { execute(): void }
class SendMail implements Job { execute() {} }
function invoke(j:Job) { j.execute() }
function choose() { return SendMail }
function make() { return new SendMail() }
function use(value:SendMail) { invoke(value) }
function unrelated() { return 4 }
"""
        target = "tasks.SendMail.execute"
        review = self.compare(
            {"tasks.ts": source},
            {"tasks.ts": source.replace("execute() {}", "execute() { return }")},
            [target],
        )
        self.assert_calls(review, target, [("tasks.invoke", "covered")])
        self.assertEqual(
            set(review.answers(target, kind="select")), {"tasks.choose", "tasks.make", "tasks.use"}
        )

    def test_documented_interface_selectors(self):
        """The same hand-over needs a selector only after its declaration loses the promise."""
        source = """interface Sink {
    /** Write only to local storage. */
    write(): void
}
class FileSink { write() {} }
function flush(s:Sink) { s.write() }
function persist() { flush(new FileSink()) }
"""
        target = "store.FileSink.write"
        update = source.replace("/** Write only to local storage. */", "")
        review = self.compare({"store.ts": source}, {"store.ts": update}, [target])
        self.assertEqual(review.sites(target, old=True, kind="select"), [])
        self.assertIn(("store.persist", "reaches"), review.answers(target, kind="select").items())
        self.assertEqual(review.obligations(), review.obligations(old=True))
        self.assertEqual(review.diff["added_obligations"], [])
        self.assertEqual(review.diff["removed_obligations"], [])


class FunctionValues(Scenario):
    """Separate choosing a function from calling through a value or a typed receiver.

    Further tests check the doc comment of an exported arrow function, dynamic imports
    with their lint, and the outline and calls of namespaces, enums and class expressions.
    """

    def test_parameter_shadows_import(self):
        """An identically named callback parameter can hold the imported function."""
        files = {
            "disk.ts": "export function save() {}",
            "app.ts": """import { save } from "./disk"
type Action = () => void
function run(save:Action) { save() }
export function commit() { run(save) }
export function preview() { run(() => {}) }
""",
        }
        target = "disk.save"
        review = self.compare(
            files, {"disk.ts": "export function save() { return true }"}, [target]
        )
        self.assert_calls(review, target, [("app.run", "unknown")])
        self.assertEqual(review.answers(target, kind="reference"), {"app.commit": "reaches"})

    def test_callback_returned_by_factory(self):
        """The selector is the function returning the callback, even without a call."""
        files = {
            "format.ts": """export function hex(x:number) { return x.toString(16) }
export function plain(x:number) { return x.toString() }
""",
            "ui.ts": """import { hex, plain } from "./format"
type Format = (n:number) => string
export function formatter():Format { return hex }
export function label(n:number) { return formatter()(n) }
""",
        }
        a, b = "format.hex", "format.plain"
        review = self.compare(
            files, {"ui.ts": files["ui.ts"].replace("return hex", "return plain")}, [a, b]
        )
        for old, target in [(True, a), (False, b)]:
            self.assertEqual(
                review.answers(target, old=old, kind="reference"), {"ui.formatter": "reaches"}
            )

    def test_nested_callback_ownership(self):
        """A local function keeps its own uses when returned from its parent."""
        files = {
            "store.ts": "export function persist(n:number) { return n }",
            "app.ts": """import { persist } from "./store"
export function makeHandler(id:number) {
    function onClick() { return persist(id) }
    return onClick
}
""",
        }
        review = self.compare(
            files,
            {"store.ts": files["store.ts"].replace("return n", "return n+1")},
            ["store.persist"],
            outline=["app.ts"],
        )
        self.assertIn(
            "makeHandler.onClick", {u["name"] for u in review.outlines["app.ts"]["units"]}
        )
        self.assert_calls(review, "store.persist", [("app.makeHandler.onClick", "reaches")])

    def test_awaited_result(self):
        """Only the uploaded item comes back from the remote factory after await."""
        target = "models.Uploaded.open"
        review = self.compare_scenario("typescript/awaited_result", [target])
        self.assert_calls(review, target, [("app.view", "reaches"), ("app.offline", "ruled_out")])

    def test_optional_callback_fields(self):
        """Optional receiver and optional method checks preserve the receiver's identity."""
        source = """class Report { finish() {} }
class Draft { finish() {} }
function save(r?:Report) { r?.finish?.() }
function skip(d:Draft|null) { d?.finish?.() }
function either(x:Report|Draft|undefined) { x?.finish() }
"""
        target = "view.Report.finish"
        review = self.compare(
            {"view.ts": source},
            {"view.ts": source.replace("Report { finish() {}", "Report { finish() { return }")},
            [target],
        )
        self.assert_calls(
            review,
            target,
            [("view.save", "reaches"), ("view.skip", "ruled_out"), ("view.either", "reaches")],
        )

    def test_index_signature(self):
        """An index signature can serve a member even if the static class has no such method."""
        source = """class FileStore { save() {} }
class Dictionary { [key:string]: any }
class Mock { save() {} }
function dynamic(d:Dictionary) { d.save() }
function separate(m:Mock) { m.save() }
"""
        target = "storage.FileStore.save"
        review = self.compare(
            {"storage.ts": source},
            {"storage.ts": source.replace("save() {}", "save() { return }", 1)},
            [target],
        )
        self.assert_calls(
            review, target, [("storage.dynamic", "unknown"), ("storage.separate", "ruled_out")]
        )

    def test_constrained_type_parameter(self):
        """An upper bound can carry a concrete method or an overriding obligation."""
        source = """class Step { run() {} }
class Upload extends Step { run() {} }
class Local { run() {} }
function dispatch<T extends Step>(x:T) { x.run() }
function send<T extends Upload>(x:T) { x.run() }
function skip<T extends Local>(x:T) { x.run() }
"""
        target = "queue.Upload.run"
        review = self.compare(
            {"queue.ts": source},
            {
                "queue.ts": source.replace(
                    "extends Step { run() {}", "extends Step { run() { return }"
                )
            },
            [target],
        )
        self.assert_calls(
            review,
            target,
            [("queue.dispatch", "covered"), ("queue.send", "reaches"), ("queue.skip", "ruled_out")],
        )

    def test_unchecked_cast(self):
        """Trust a cast on untyped input and tell the reviewer which claim ruled out this call."""
        source = """class Disk { save() {} }
class Remote { save() {} }
function write(raw:unknown) { (raw as Disk).save() }
"""
        target = "store.Remote.save"
        review = self.compare(
            {"store.ts": source}, {"store.ts": source.replace("as Disk", "as Remote")}, [target]
        )
        for old, typ, answer in [(True, "Disk", "ruled_out"), (False, "Remote", "reaches")]:
            (site,) = review.sites(target, old=old, kind="call")
            self.assertEqual(site["answer"], answer)
            claim = site["claim"]
            self.assertEqual(claim["path"], "store.ts")
            text = source if old else source.replace("as Disk", "as Remote")
            self.assertLessEqual(text.index("function write"), claim["start"])
            self.assertLessEqual(claim["start"], text.index(typ, text.index("raw as")))

    def test_unknown_assignment(self):
        """An untyped reassignment can defeat a seemingly safe constructor exclusion."""
        source = """class Local { open() {} }
class Remote { open() {} }
function run(plugin:any) {
    let f=new Local()
    f.open()
}
"""
        target = "store.Remote.open"
        edit = source.replace("f.open()", "f=plugin.load()\n    f.open()")
        review = self.compare({"store.ts": source}, {"store.ts": edit}, [target])
        self.assert_calls(review, target, [("store.run", "ruled_out")], old=True)
        self.assert_calls(review, target, [("store.run", "unknown")])

    def test_bind_extracts_method(self):
        """Function.bind reads a concrete method when preparing an event handler."""
        source = """class Report { send() {} }
class Preview { send() {} }
function install(r:Report) { return r.send.bind(r) }
function demo(p:Preview) { return p.send.bind(p) }
"""
        target = "view.Report.send"
        review = self.compare(
            {"view.ts": source},
            {"view.ts": source.replace("send() {}", "send() { return }", 1)},
            [target],
        )
        self.assert_calls(
            review,
            target,
            [("view.install", "reaches"), ("view.demo", "ruled_out")],
            kinds=("read", "reference"),
        )

    def test_exported_const_arrow_docstring(self):
        """Editing a JSDoc comment before export const fn = ... attaches only to that unit."""
        source = """export class Disk { save(): void {} }
/** Persist disk state. */
export const persist = (d: Disk) => d.save()
export const untouched = (d: Disk) => d.save()
"""
        review = self.compare(
            {"store.ts": source},
            {"store.ts": source.replace("Persist disk state.", "Flush disk buffer.")},
            [],
            outline=["store.ts"],
        )
        self.assertEqual(review.diff["candidates"], ["store.persist"])
        unit = next(u for u in review.outlines["store.ts"]["units"] if u["name"] == "persist")
        self.assertIn("Flush disk buffer.", unit["doc"])

    def test_non_null_callee_optional_cast_and_satisfies(self):
        """Normalize non-null !, optional chains inside casts, <T> assertions, and satisfies."""
        review = self.compare_scenario(
            "typescript/non_null_callee_optional_cast_and_satisfies", ["app.Disk.save"]
        )
        self.assert_calls(
            review,
            "app.Disk.save",
            [
                ("app.viaNonNull", "reaches"),
                ("app.viaOptCast", "reaches"),
                ("app.viaAngleCast", "reaches"),
                ("app.viaSatisfies", "reaches"),
            ],
        )
        claims = [c for c in review.lint["diagnostics"] if c["kind"] == "type_claim"]
        self.assertEqual(len(claims), 2)
        self.assertFalse(any("const" in c["message"] for c in claims))

    def test_dynamic_import_and_lint(self):
        """Static await import('./mod') links callers while dynamic specifiers emit lint."""
        review = self.compare_scenario("typescript/dynamic_import_and_lint", ["mod", "mod.save"])
        self.assert_calls(
            review,
            "mod",
            [("app.loadCall", "reaches"), ("app.loadSideEffect", "reaches")],
            kinds=("import",),
        )
        self.assert_calls(review, "mod.save", [("app.loadCall", "reaches")])
        dyn = [d for d in review.lint["diagnostics"] if d["kind"] == "dynamic_lookup"]
        self.assertEqual(len(dyn), 1)
        self.assertEqual(dyn[0]["path"], "app.ts")
        self.assertIn("dynamic import", dyn[0]["message"])

    def test_namespaces_enums_class_exprs_this_param_and_field_init(self):
        """Support namespaces, enums, default classes, explicit this, and this.dep inits."""
        review = self.compare_scenario(
            "typescript/namespaces_enums_class_exprs_this_param_and_field_init",
            ["app.Geom.Pt.move", "app.Dep.run", "app.Anon.ping", "app.default.pong"],
            outline=["app.ts"],
        )
        unit_names = {u["name"]: u["kind"] for u in review.outlines["app.ts"]["units"]}
        self.assertEqual(unit_names["Mode"], "class")
        self.assertEqual(unit_names["Geom"], "module")
        self.assertEqual(unit_names["Geom.Utils"], "module")
        self.assertEqual(unit_names["Geom.reset"], "function")
        self.assertEqual(unit_names["Anon"], "class")
        self.assertEqual(unit_names["default"], "class")
        self.assert_calls(
            review,
            "app.Geom.Pt.move",
            [
                ("app.Geom.area", "reaches"),
                ("app.Geom.reset", "reaches"),
                ("app.Geom.Utils.scale", "reaches"),
            ],
        )
        self.assert_calls(
            review,
            "app.Dep.run",
            [("app.Box.go", "reaches"), ("app.withThis", "reaches")],
        )
        self.assert_calls(review, "app.Anon.ping", [("app.callAnon", "reaches")])
