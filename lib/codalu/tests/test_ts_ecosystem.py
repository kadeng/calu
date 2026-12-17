"""Review TypeScript applications that pass control to a library or language construct.

Each comparison uses Scenario's temporary checkout and four worker runs. The small library
declarations model only the signatures each program needs. The tests don't install
packages, execute the TypeScript or ask a compiler to resolve a call.
"""

from scenario import Scenario


class Application(Scenario):
    """Compare both versions of a temporary project after one edit."""

    def change(self, files, path, before, after, *targets, **options):
        """Return a review after replacing a single source fragment.

        Args:
            files: Original project, including any synthetic library declarations.
            path: Project file to edit.
            before: Unique fragment in that file.
            after: Replacement source.
            *targets: Qualified names for the impact query.
            **options: Additional queries and scope settings for Scenario.compare.

        Returns:
            The two-view review, after checking all four indexing modes.
        """
        self.assertEqual(files[path].count(before), 1)
        return self.compare(files, {path: files[path].replace(before, after)}, targets, **options)


class Iteration(Application):
    """Separate iteration contracts from explicit calls in loops and callbacks."""

    ITEMS = """export class Upload { send(): number { return 1 } }
export class Local { send(): number { return 2 } }
"""
    TARGET = "jobs.Upload.send"

    def jobs(self, body):
        """Compare one method change under loop bodies in a separate source file.

        Args:
            body: Functions that can use the two imported classes.

        Returns:
            The review of Upload.send in both versions of the temporary project.
        """
        files = {
            "jobs.ts": self.ITEMS,
            "run.ts": 'import { Upload, Local } from "./jobs"\n' + body,
        }
        return self.change(files, "jobs.ts", "return 1", "return 3", self.TARGET)

    def test_for_of_arrays(self):
        """The declared element type decides dispatch, including for a readonly array."""
        review = self.jobs("""
export function batch(items: Upload[]) {
    for (const job of items) job.send()
}
export function preview(items: ReadonlyArray<Local>) {
    for (const job of items) job.send()
}
""")
        self.assert_calls(
            review, self.TARGET, [("run.batch", "reaches"), ("run.preview", "ruled_out")]
        )

    def test_set_and_async_iterable(self):
        """Project the declared element type through synchronous and asynchronous loops."""
        review = self.jobs("""
export async function stream(items: AsyncIterable<Upload>) {
    for await (const job of items) job.send()
}
export function flush(items: Set<Local>) {
    for (const job of items) job.send()
}
""")
        self.assert_calls(
            review, self.TARGET, [("run.stream", "reaches"), ("run.flush", "ruled_out")]
        )

    def test_for_each_parameters(self):
        """Infer element types for typed collection callbacks and honor explicit annotations."""
        review = self.jobs("""
export function batch(items: Upload[]) { items.forEach((job: Upload) => job.send()) }
export function preview(items: Local[]) { items.forEach((job: Local) => job.send()) }
export function inferred(items: Upload[]) { items.forEach(job => job.send()) }
export function inferredLocal(items: Local[]) { items.forEach(job => job.send()) }
export function untyped(run: (cb: (x: any) => void) => void) { run(job => job.send()) }
""")
        self.assert_calls(
            review,
            self.TARGET,
            [
                ("run.batch", "reaches"),
                ("run.preview", "ruled_out"),
                ("run.inferred", "reaches"),
                ("run.inferredLocal", "ruled_out"),
                ("run.untyped", "unknown"),
            ],
        )

    def test_callback_shadowing(self):
        """A callback parameter shadows an unrelated outer binding of the same name."""
        review = self.jobs("""
export function drain(job: Local, pending: Upload[]) {
    job.send()
    pending.forEach((job: Upload) => job.send())
    job.send()
}
""")
        self.assertCountEqual(
            [(s["line"], s["answer"]) for s in review.sites(self.TARGET, kind="call")],
            [(4, "ruled_out"), (5, "reaches"), (6, "ruled_out")],
        )

    def test_unannotated_callback_shadowing(self):
        """Unannotated callback params shadow outer bindings and infer collection elements."""
        review = self.jobs("""
export function drain(job: Local, pending: Upload[], run: (cb: (x: any) => void) => void) {
    pending.forEach(job => job.send())
    run(job => job.send())
    job.send()
}
""")
        self.assertCountEqual(
            [(s["line"], s["answer"]) for s in review.sites(self.TARGET, kind="call")],
            [(4, "reaches"), (5, "unknown"), (6, "ruled_out")],
        )

    def test_arrow_captures_this(self):
        """An anonymous arrow inside forEach keeps its enclosing method's this."""
        files = {
            "log.ts": """class Audit {
    record(value:string) { return value }
    batch(rows:string[]) { rows.forEach(row => this.record(row)) }
}
class Preview {
    record(value:string) { return value }
    batch(rows:string[]) { rows.forEach(row => this.record(row)) }
}
"""
        }
        target = "log.Audit.record"
        review = self.change(
            files,
            "log.ts",
            "class Audit {\n    record(value:string) { return value }",
            "class Audit {\n    record(value:string) { return value.trim() }",
            target,
        )
        self.assert_calls(
            review, target, [("log.Audit.batch", "reaches"), ("log.Preview.batch", "ruled_out")]
        )

    def test_for_each_named_callback(self):
        """Changing the callback affects the code passing it to forEach, with no direct call."""
        files = {
            "sink.ts": "export function append(row:string) { return row }",
            "log.ts": """import { append } from "./sink"
export function replay(rows:string[]) { rows.forEach(append) }
export function later() { return (rows:string[]) => rows.forEach(append) }
""",
        }
        target = "sink.append"
        review = self.change(files, "sink.ts", "return row", "return row.trim()", target)
        self.assert_calls(
            review,
            target,
            [("log.replay", "reaches"), ("log.later", "reaches")],
            kinds=("reference",),
        )
        self.assert_calls(review, target, [])

    def test_iterator_conventions(self):
        """Language iterator symbols get convention checks, even without a named call."""
        files = {
            "pages.ts": """export class Pages {
    *[Symbol.iterator]() { yield 1 }
    async *[Symbol.asyncIterator]() { yield 2 }
}
export async function read(pages:Pages) {
    for (const n of pages) console.log(n)
    for await (const n of pages) console.log(n)
}
"""
        }
        # Ask the outline so the test doesn't prescribe the spelling of a computed key.
        index = self.change(files, "pages.ts", "yield 1", "yield 3", outline=["pages.ts"])
        names = [
            "pages." + u["name"]
            for u in index.outlines["pages.ts"]["units"]
            if u["name"].startswith("Pages.") and "iterator" in u["name"].lower()
        ]
        self.assertEqual(len(names), 2)
        review = self.change(files, "pages.ts", "yield 1", "yield 3", *names)
        self.assertEqual(
            {i for i, d in review.obligations() if d.startswith("convention.")}, set(names)
        )
        for name in names:
            self.assertEqual(review.sites(name), [])
            self.assertEqual(review.sites(name, old=True), [])


class LibraryCallbacks(Application):
    """Review callback selection where libraries can retain, invoke or discard functions."""

    def test_event_listener_lifetime(self):
        """Both installing and removing a handler reference it. Dispatch names no handler."""
        files = {
            "handler.ts": "export function resize(event:Event) { return event.type }",
            "ui.ts": """import { resize } from "./handler"
export function mount() { window.addEventListener("resize", resize) }
export function unmount() { window.removeEventListener("resize", resize) }
export function notify() { window.dispatchEvent(new Event("resize")) }
""",
        }
        target = "handler.resize"
        review = self.change(files, "handler.ts", "event.type", "event.timeStamp", target)
        self.assertEqual(review.answers(target), {"ui.mount": "reaches", "ui.unmount": "reaches"})
        self.assert_calls(review, target, [])

    def test_promise_handlers(self):
        """Each outcome selects its own callback, even on a chain of fluent calls."""
        files = {
            "response.ts": """export function parse(body:string) { return body.trim() }
export function retry(error:unknown) { return String(error) }
export function finish() { return true }
""",
            "fetch.ts": """import { parse, retry, finish } from "./response"
export function read(p:Promise<string>) {
    return p.then(parse).catch(retry).finally(finish)
}
""",
        }
        targets = ["response.parse", "response.retry", "response.finish"]
        review = self.change(files, "response.ts", "body.trim()", "body.toLowerCase()", *targets)
        for target in targets:
            self.assert_calls(review, target, [("fetch.read", "reaches")], kinds=("reference",))
            self.assert_calls(review, target, [])

    def test_express_handler_reexport(self):
        """Swapping an Express route handler's re-export changes the untouched registration."""
        files = {
            "express.d.ts": "export interface Router { post(path:string, handler:()=>void): void }",
            "disk.ts": "export function save() { return 1 }",
            "cloud.ts": "export function save() { return 2 }",
            "storage/index.ts": 'export { save as put } from "../disk.js"',
            "server.ts": """import type { Router } from "./express"
import { put as store } from "./storage/index.js"
export function install(router:Router) { router.post("/write", store) }
""",
        }
        a, b = "disk.save", "cloud.save"
        review = self.change(files, "storage/index.ts", "disk.js", "cloud.js", a, b)
        self.assertTrue({a, b}.issubset(review.diff["candidates"]))
        self.assertTrue(any(d["old"] == a and d["new"] == b for d in review.diff["bindings"]))
        for old, chosen, other in ((True, a, b), (False, b, a)):
            self.assertEqual(
                review.answers(chosen, old=old, kind="reference"), {"server.install": "reaches"}
            )
            self.assertEqual(
                review.answers(other, old=old, kind="reference"), {"server.install": "ruled_out"}
            )
            self.assert_calls(review, chosen, [], old=old)

    def test_observable_pipeline(self):
        """A predicate is passed directly. A conversion runs inside a map callback."""
        files = {
            "rxjs.d.ts": """export interface Observable<T> {
    pipe(...steps: Array<(item:T) => unknown>): Observable<T>
}
export declare function filter<T>(fn: (value:T) => boolean): (value:T) => T
export declare function map<T>(fn: (value:T) => T): (value:T) => T
""",
            "clean.ts": """export function valid(x:number) { return x > 0 }
export function convert(x:number) { return x * 10 }
""",
            "stream.ts": """import { Observable, filter, map } from "./rxjs"
import { valid, convert } from "./clean"
export function transform(input:Observable<number>) {
    return input.pipe(filter(valid), map((x:number) => convert(x)))
}
""",
        }
        a, b = "clean.valid", "clean.convert"
        review = self.change(files, "clean.ts", "x > 0", "x >= 0", a, b)
        self.assert_calls(review, a, [("stream.transform", "reaches")], kinds=("reference",))
        self.assert_calls(review, a, [])
        self.assert_calls(review, b, [("stream.transform", "reaches")])

    def test_extract_comparator(self):
        """Passing an unbound compare method to sort still selects its declaration."""
        files = {
            "sort.ts": """class Length {
    compare(a:string, b:string) { return a.length - b.length }
}
class Alphabetical {
    compare(a:string, b:string) { return a.localeCompare(b) }
}
function shortest(rows:string[], order:Length) { return rows.sort(order.compare) }
function byName(rows:string[], order:Alphabetical) { return rows.sort(order.compare) }
"""
        }
        target = "sort.Length.compare"
        review = self.change(files, "sort.ts", "a.length - b.length", "b.length - a.length", target)
        self.assert_calls(
            review,
            target,
            [("sort.shortest", "reaches"), ("sort.byName", "ruled_out")],
            kinds=("read", "reference"),
        )
        self.assert_calls(review, target, [])

    def test_debounced_callback(self):
        """An arrow passed to a debounce helper can still call a concrete method."""
        files = {
            "lodash.d.ts": "export declare function debounce(fn:()=>void, ms:number): ()=>void",
            "draft.ts": """import { debounce } from "./lodash"
class Draft { save() { return true } }
class Local { save() { return false } }
export function install(d:Draft) { return debounce(() => d.save(), 100) }
export function preview(d:Local) { return debounce(() => d.save(), 100) }
""",
        }
        target = "draft.Draft.save"
        review = self.change(files, "draft.ts", "return true", "return false", target)
        self.assert_calls(
            review, target, [("draft.install", "reaches"), ("draft.preview", "ruled_out")]
        )

    def test_named_arrow_comparator(self):
        """A named arrow has its own contract, even when it is only passed to sort."""
        files = {
            "order.ts": """export const compare = (a:string, b:string) => a.localeCompare(b)
""",
            "ui.ts": """import { compare } from "./order"
export function menu(rows:string[]) { return rows.sort(compare) }
""",
        }
        target = "order.compare"
        review = self.change(files, "order.ts", "a.localeCompare(b)", "b.localeCompare(a)", target)
        self.assertIn(target, review.diff["candidates"])
        self.assert_calls(review, target, [("ui.menu", "reaches")], kinds=("reference",))
        self.assert_calls(review, target, [])

    def test_function_call_and_apply(self):
        """Explicit call and apply both read the function they invoke."""
        files = {
            "store.ts": "export function put(k:string,v:string) { return k + v }",
            "client.ts": """import { put } from "./store"
export function save(k:string,v:string) { return put.call(undefined,k,v) }
export function replay(pair:[string,string]) { return put.apply(undefined,pair) }
""",
        }
        target = "store.put"
        review = self.change(files, "store.ts", "k + v", "k + v.trim()", target)
        self.assertEqual(
            review.answers(target), {"client.save": "reaches", "client.replay": "reaches"}
        )


class ReactComponents(Application):
    """Check the names the app actually chooses in JSX and in callbacks for hooks."""

    def test_component_and_callback_aliases(self):
        """A JSX tag and the handler passed as a prop are separate choices in one unit."""
        files = {
            "button.tsx": """export function Button(props:{onClick: () => void}) { return null }
export function save() { return true }
""",
            "page.tsx": """import { Button as Submit, save } from "./button"
export function Form() { return <Submit onClick={save} /> }
""",
        }
        component, handler = "button.Button", "button.save"
        review = self.change(files, "button.tsx", "return true", "return false", component, handler)
        self.assertEqual(review.answers(component, path="page.tsx").get("page.Form"), "reaches")
        self.assert_calls(review, handler, [("page.Form", "reaches")], kinds=("reference",))
        self.assert_calls(review, handler, [])

    def test_namespaced_component(self):
        """A namespace-qualified JSX tag selects a component in that namespace only."""
        files = {
            "edit.tsx": "export function Panel() { return null }",
            "view.tsx": "export function Panel() { return null }",
            "page.tsx": """import * as Edit from "./edit"
import * as View from "./view"
export function Editor() { return <Edit.Panel /> }
export function Reader() { return <View.Panel /> }
""",
        }
        target = "edit.Panel"
        review = self.change(files, "edit.tsx", "return null", "return 'edit'", target)
        self.assertEqual(
            review.answers(target, path="page.tsx"),
            {"page.Editor": "reaches", "page.Reader": "ruled_out"},
        )

    def test_effect_and_cleanup(self):
        """Both setup and cleanup calls count without predicting when React runs them."""
        files = {
            "react.d.ts": """export declare function useEffect(
    effect: () => void | (() => void), dependencies: readonly unknown[]
): void
""",
            "socket.ts": """export class Room {
    connect(): void {}
    disconnect(): void {}
}
""",
            "chat.tsx": """import { useEffect } from "./react"
import type { Room } from "./socket"
export function Chat({ room }: { room: Room }) {
    useEffect(() => {
        room.connect()
        return () => room.disconnect()
    }, [room])
    return null
}
export function ChatProps(props: { room: Room }) {
    useEffect(() => {
        props.room.connect()
        return () => props.room.disconnect()
    }, [props.room])
    return null
}
""",
        }
        targets = ["socket.Room.connect", "socket.Room.disconnect"]
        review = self.change(
            files, "socket.ts", "disconnect(): void {}", "disconnect(): void { return }", *targets
        )
        for target in targets:
            self.assert_calls(
                review, target, [("chat.Chat", "reaches"), ("chat.ChatProps", "reaches")]
            )

    def test_memo_component_reference(self):
        """The file initializer picks the component passed to memo."""
        files = {
            "react.d.ts": "export declare function memo<T>(component:T): T",
            "row.tsx": "export function Row() { return null }",
            "list.tsx": """import { memo } from "./react"
import { Row } from "./row"
export const Cached = memo(Row)
export function List() { return <Cached /> }
""",
        }
        target = "row.Row"
        review = self.change(files, "row.tsx", "return null", "return 'entry'", target)
        self.assert_calls(review, target, [("list", "reaches")], kinds=("reference",))
        self.assert_calls(review, target, [])


class Initialization(Application):
    """Track class definition effects independently from later calls to class members."""

    def test_class_and_method_decorators(self):
        """Decorating a class and its method runs in the module that defines them."""
        files = {
            "hooks.ts": """export function service(ctor: Function) { return }
export function trace(handler: Function) { return }
""",
            "api.ts": """import { service, trace } from "./hooks"
@service
export class Api {
    @trace
    fetch() { return 1 }
}
""",
        }
        names = ["hooks.service", "hooks.trace"]
        review = self.change(files, "hooks.ts", "ctor: Function", "ctor: object", *names)
        for target in names:
            (site,) = review.sites(target, kind="decorate")
            self.assertEqual((site["owner"], site["answer"]), ("api", "reaches"))
            self.assertTrue(site["on_definition"].startswith("api.Api"))

    def test_decorator_factory(self):
        """A decorator factory and the expression computing its arguments both execute."""
        files = {
            "hooks.ts": """export function policy() { return "local" }
export function audit(mode:string) { return (handler: Function) => {} }
""",
            "storage.ts": """import { audit as check, policy } from "./hooks"
export class Storage {
    @check(policy())
    save() { return 0 }
}
""",
        }
        targets = ["hooks.audit", "hooks.policy"]
        review = self.change(files, "hooks.ts", "local", "remote", *targets)
        for target in targets:
            sites = review.sites(target, kind="call")
            self.assertEqual([(s["owner"], s["answer"]) for s in sites], [("storage", "reaches")])
            self.assertTrue(sites[0]["on_definition"].startswith("storage.Storage"))

    def test_static_initializers(self):
        """Static fields and static blocks execute on class definition, methods later."""
        files = {
            "registry.ts": "export function register(id:string) { return id }",
            "workers.ts": """import { register } from "./registry"
class WorkerPool {
    static token = register("pool")
    static { register("ready") }
    start() { return register("running") }
}
""",
        }
        target = "registry.register"
        review = self.change(files, "registry.ts", "return id", "return id.trim()", target)
        self.assert_calls(
            review,
            target,
            [
                ("workers", "reaches"),
                ("workers", "reaches"),
                ("workers.WorkerPool.start", "reaches"),
            ],
        )
        for s in review.sites(target, kind="call", owner="workers"):
            self.assertEqual(s["on_definition"], "workers.WorkerPool")


class LibraryContracts(Application):
    """Use library type declarations and strategy interfaces to check dispatch."""

    def test_sdk_slot(self):
        """A declaration file can bind an app strategy to a documented SDK interface."""
        files = {
            "sdk.d.ts": """export interface Sender {
    /** Send one message to the selected channel. */
    send(message:string): void
}
export declare function install(sender: Sender): void
""",
            "app.ts": """import { install } from "./sdk.js"
import type { Sender } from "./sdk.js"
export class Mail { send(message:string) { return message } }
export class Unused { send(message:string) { return message } }
export function register() { install(new Mail()) }
export function dispatch(sender: Sender) { sender.send("go") }
""",
        }
        target, other = "app.Mail.send", "app.Unused.send"
        review = self.change(
            files,
            "app.ts",
            "class Mail { send(message:string) { return message }",
            "class Mail { send(message:string) { return message.trim() }",
            target,
            other,
            settings={"judgement": ["app.ts"]},
        )
        self.assert_calls(review, target, [("app.dispatch", "covered")])
        self.assert_calls(review, other, [("app.dispatch", "covered")])
        (row,) = [
            o
            for o in review.bindings[False]["obligations"]
            if o["implementation"] == target and o["check"] == "compatibility"
        ]
        self.assertTrue(row["declaration"].endswith(".Sender.send"))
        self.assertTrue(row["documented"])
        self.assertEqual([w["location"]["owner"] for w in row["witnesses"]], ["app.register"])

    def test_strategy_constructor(self):
        """A constructor parameter property stores a strategy behind its interface."""
        files = {
            "tasks.ts": """interface Task {
    /** Finish this task synchronously. */
    run(): void
}
class Upload { run() { return 1 } }
class Preview { run() { return 2 } }
class Queue {
    constructor(private job: Task) {}
    tick() { this.job.run() }
}
export function makeQueue() { return new Queue(new Upload()) }
"""
        }
        a, b = "tasks.Upload.run", "tasks.Preview.run"
        review = self.change(files, "tasks.ts", "new Upload()", "new Preview()", a, b)
        for old, chosen, other in ((True, a, b), (False, b, a)):
            self.assert_calls(review, chosen, [("tasks.Queue.tick", "covered")], old=old)
            self.assert_calls(review, other, [("tasks.Queue.tick", "covered")], old=old)
            compat = {
                (o["implementation"], o["declaration"])
                for o in review.bindings[old]["obligations"]
                if o["check"] == "compatibility"
            }
            self.assertEqual(compat, {(chosen, "tasks.Task.run")})

    def test_strategy_collection(self):
        """Assigning a strategy array creates the obligation that covers loop dispatch."""
        files = {
            "renderer.ts": """interface Filter {
    /** Return one filtered row. */
    apply(row:string): string
}
class Trim { apply(row:string) { return row.trim() } }
class Lower { apply(row:string) { return row.toLowerCase() } }
const filters: Filter[] = [new Trim()]
export function pipeline(row:string) {
    for (const step of filters) row = step.apply(row)
    return row
}
"""
        }
        first, second = "renderer.Trim.apply", "renderer.Lower.apply"
        review = self.change(files, "renderer.ts", "new Trim()", "new Lower()", first, second)
        for old, chosen, other in ((True, first, second), (False, second, first)):
            self.assert_calls(review, chosen, [("renderer.pipeline", "covered")], old=old)
            self.assert_calls(review, other, [("renderer.pipeline", "covered")], old=old)
            compat = {
                (o["implementation"], o["declaration"])
                for o in review.bindings[old]["obligations"]
                if o["check"] == "compatibility"
            }
            self.assertEqual(compat, {(chosen, "renderer.Filter.apply")})

    def test_reexported_strategy_choice(self):
        """A re-export alone can change which implementation owes a method contract."""
        files = {
            "disk.ts": "export class Store { write() { return 1 } }",
            "cloud.ts": "export class Store { write() { return 2 } }",
            "provider.ts": 'export { Store } from "./disk"',
            "app.ts": """import { Store } from "./provider"
interface Writer {
    /** Persist the message. */
    write(): number
}
function flush(out: Writer) { return out.write() }
export function backup() { return flush(new Store()) }
""",
        }
        a, b = "disk.Store.write", "cloud.Store.write"
        review = self.change(files, "provider.ts", "disk", "cloud", a, b)
        self.assertTrue({"disk.Store", "cloud.Store"}.issubset(review.diff["candidates"]))
        for old, chosen, other in ((True, a, b), (False, b, a)):
            compat = {
                (o["implementation"], o["declaration"])
                for o in review.bindings[old]["obligations"]
                if o["check"] == "compatibility"
            }
            self.assertEqual(compat, {(chosen, "app.Writer.write")})
            self.assert_calls(review, chosen, [("app.flush", "covered")], old=old)
            self.assert_calls(review, other, [("app.flush", "covered")], old=old)

    def test_factory_result_from_declaration(self):
        """A library's declared return can reach an app method through another module."""
        files = {
            "model.ts": """export class Account { refresh() { return 1 } }
export class Session { refresh() { return 2 } }
""",
            "client.d.ts": """import type { Account, Session } from "./model"
export declare function getAccount(): Account
export declare function getSession(): Session
""",
            "app.ts": """import { getAccount, getSession } from "./client"
export function refreshAccount() { return getAccount().refresh() }
export function refreshSession() { return getSession().refresh() }
""",
        }
        target = "model.Session.refresh"
        review = self.change(files, "model.ts", "return 2", "return 3", target)
        self.assert_calls(
            review, target, [("app.refreshAccount", "ruled_out"), ("app.refreshSession", "reaches")]
        )

    def test_arrow_class_fields_and_static_methods(self):
        """Treat arrow fields as bound methods and exclude static methods from interfaces."""
        source = """export interface Closeable {
    /** Close this handle. */
    close(): void
}
export class Base {
    close(): void {}
}
export class Handle extends Base implements Closeable {
    helper(): void {}
    close = () => { this.helper() }
}
export class StructuralHandle {
    close = () => {}
}
export class StaticOnly {
    static close(): void {}
}
export function finish(c: Closeable): void { c.close() }
export function viaSub(h: Handle): void { h.close() }
export function viaStatic(): void { StaticOnly.close() }
"""
        edited = source.replace("helper(): void {}", "helper(): void { return }")
        review = self.compare(
            {"app.ts": source},
            {"app.ts": edited},
            [
                "app.Base.close",
                "app.Handle.close",
                "app.Handle.helper",
                "app.StructuralHandle.close",
                "app.StaticOnly.close",
            ],
            outline=["app.ts"],
        )
        unit_names = {u["name"]: u["kind"] for u in review.outlines["app.ts"]["units"]}
        self.assertEqual(unit_names["Handle.close"], "method")
        self.assertEqual(unit_names["StaticOnly.close"], "method")
        # Modifying Handle.helper reaches only Handle.close (bound via `this`), not module scope.
        self.assert_calls(review, "app.Handle.helper", [("app.Handle.close", "reaches")])
        # Calling h.close() on Handle resolves to override Handle.close, ruling out Base.close;
        # StaticOnly.close() rules out Base.close while finish(c: Closeable) covers Base.close.
        self.assert_calls(
            review,
            "app.Base.close",
            [
                ("app.finish", "covered"),
                ("app.viaSub", "ruled_out"),
                ("app.viaStatic", "ruled_out"),
            ],
        )
        self.assert_calls(
            review,
            "app.Handle.close",
            [("app.finish", "covered"), ("app.viaSub", "reaches"), ("app.viaStatic", "ruled_out")],
        )
        # StructuralHandle arrow field matches Closeable; StaticOnly.close must NOT match Closeable.
        self.assert_calls(
            review,
            "app.StructuralHandle.close",
            [
                ("app.finish", "covered"),
                ("app.viaSub", "ruled_out"),
                ("app.viaStatic", "ruled_out"),
            ],
        )
        self.assert_calls(
            review,
            "app.StaticOnly.close",
            [
                ("app.finish", "ruled_out"),
                ("app.viaSub", "ruled_out"),
                ("app.viaStatic", "reaches"),
            ],
        )
        compat = {
            (o["implementation"], o["declaration"])
            for o in review.bindings[False]["obligations"]
            if o["declaration"] == "app.Closeable.close"
        }
        self.assertIn(("app.Handle.close", "app.Closeable.close"), compat)
        self.assertNotIn(("app.StaticOnly.close", "app.Closeable.close"), compat)

    def test_commonjs_exports_and_require_aliases(self):
        """Track CommonJS module.exports, exports.x, export =, and destructured require aliases."""
        files = {
            "store.cjs": """function save() {}
function drop() {}
module.exports = { save, remove: drop }
""",
            "props.cjs": """exports.ping = function() {}
""",
            "solo.cjs": """function solo() {}
module.exports = solo
""",
            "compat.ts": """export = class Client {
    run(): void {}
}
""",
            "app.cjs": """const { save: renamedSave } = require("./store")
const { remove } = require("./store")
const props = require("./props")
const runSolo = require("./solo")
function callRenamed() { renamedSave() }
function callAlias() { remove() }
function callProp() { props.ping() }
function callSolo() { runSolo() }
function shadowed(require) {
    const { save } = require("./store")
    return save()
}
module.exports = { callRenamed, callAlias, callProp, callSolo, shadowed }
""",
            "ts_app.ts": """import Client = require("./compat")
export function exec(): void { new Client().run() }
""",
        }
        targets = ["store.save", "store.drop", "props.ping", "solo.solo", "compat.Client.run"]
        edited_store = files["store.cjs"].replace(
            "function save() {}", "function save() { return 1 }"
        )
        review = self.compare(
            files,
            {"store.cjs": edited_store},
            targets,
        )
        self.assert_calls(
            review,
            "store.save",
            [("app.callRenamed", "reaches"), ("app.shadowed", "unknown")],
        )
        self.assert_calls(
            review,
            "store.drop",
            [("app.callAlias", "reaches")],
        )
        self.assert_calls(review, "props.ping", [("app.callProp", "reaches")])
        self.assert_calls(review, "solo.solo", [("app.callSolo", "reaches")])
        self.assert_calls(review, "compat.Client.run", [("ts_app.exec", "reaches")])

    def test_destructuring_params_locals_loops_and_assign(self):
        """Destructured object/array bindings resolve methods and emit member reads."""
        files = {
            "ns.ts": "export function save() {}\nexport function ignore() {}",
            "app.ts": """import * as ns from "./ns"
export interface Closeable {
    /** Close resource. */
    close(): void
}
export class File implements Closeable {
    close(): void {}
}
export class Other {
    close(): void {}
}
export function viaParam({ close }: Closeable): void { close() }
export function viaRenamed({ close: shut }: File): void { shut() }
export function viaLocal(f: File): void {
    const { close } = f
    close()
}
export function viaLoop(files: File[]): void {
    for (const { close } of files) close()
}
export function viaArray(pair: [File, Other]): void {
    const [first] = pair
    first.close()
}
export function viaAssign(f: File): void {
    let close = () => {}
    ({ close } = f)
    close()
}
export function viaNs(): void {
    const { save: s } = ns
    s()
}
export function negative({ close }: Other): void { close() }
""",
        }
        edited_app = files["app.ts"].replace(
            "close(): void {}\n}", "close(): void { return }\n}", 1
        )
        review = self.compare(
            files,
            {"app.ts": edited_app},
            ["app.File.close", "ns.save"],
        )
        self.assert_calls(
            review,
            "app.File.close",
            [
                ("app.viaParam", "covered"),
                ("app.viaRenamed", "reaches"),
                ("app.viaLocal", "reaches"),
                ("app.viaLoop", "reaches"),
                ("app.viaArray", "reaches"),
                ("app.viaAssign", "reaches"),
                ("app.negative", "ruled_out"),
            ],
            kinds=("call", "read"),
        )
        self.assert_calls(
            review,
            "ns.save",
            [("app.viaNs", "reaches")],
            kinds=("call", "read"),
        )

    def test_ts_ir_and_ast_regressions(self):
        """Cover shadowed re-exports, static accessors, block scopes, CJS chains, and TS writes."""
        files = {
            "other.ts": "export function run(): number { return 1 }\n",
            "mid.ts": """function run(): number { return 2 }
export { run } from "./other"
export function localCall(): number { return run() }
""",
            "consumer.ts": """import * as mid from "./mid"
export function extCall(): number { return mid.run() }
""",
            "blocks.ts": """export class Circle { draw(): void {} }
export class Square { draw(): void {} }
export interface Props { room: Circle }
export function testScopes(flag: boolean, props: Props): void {
    const t = new Circle()
    if (flag) {
        let t = new Square()
        t.draw()
    }
    t.draw()
    const { room }: { room: Circle } = props
    room.draw()
}
""",
            "comments.ts": """export interface Named {
    /** Name. */
    name(): string
}
// do not export
// codalu: implements Named
class Hidden {
    name(): string { return "x" }
}
export function useHidden(h: Hidden): string { return h.name() }
""",
            "accessors.ts": """export class Cfg {
    static get mode(): string { return "a" }
    static set mode(_v: string) {}
    val: number = 0
}
export function mutate(c: Cfg): void {
    c.val! = 1
}
""",
            "leaf.cjs": """function leafFn() { return 1 }
function helperFn() { return 2 }
module.exports = leafFn
module.exports.helper = helperFn
""",
            "chain.cjs": """module.exports = require("./leaf")
""",
            "cjs_use.cjs": """const leaf = require("./chain")
function runLeaf() { return leaf() }
function runHelper() { return leaf.helper() }
module.exports = { runLeaf, runHelper }
""",
        }
        review = self.compare(
            files,
            {"other.ts": "export function run(): number { return 3 }\n"},
            [
                "other.run",
                "mid.run",
                "blocks.Circle.draw",
                "blocks.Square.draw",
                "leaf.leafFn",
                "leaf.helperFn",
            ],
            outline=["accessors.ts"],
        )
        # Local `mid.localCall` reaches `mid.run`; external `consumer.extCall` reaches `other.run`.
        self.assert_calls(
            review,
            "other.run",
            [("consumer.extCall", "reaches"), ("mid.localCall", "ruled_out")],
        )
        self.assert_calls(
            review,
            "mid.run",
            [("consumer.extCall", "ruled_out"), ("mid.localCall", "reaches")],
        )
        # Block-scope `let t = new Square()` stays isolated; `{ room }: { room: Circle }` resolves.
        circle_hits = [
            (s["expression"], s["answer"])
            for s in review.sites("blocks.Circle.draw", owner="blocks.testScopes")
        ]
        self.assertEqual(circle_hits.count(("t.draw", "reaches")), 1)
        self.assertEqual(circle_hits.count(("t.draw", "ruled_out")), 1)
        self.assertIn(("room.draw", "reaches"), circle_hits)
        square_hits = [
            (s["expression"], s["answer"])
            for s in review.sites("blocks.Square.draw", owner="blocks.testScopes")
        ]
        self.assertEqual(square_hits.count(("t.draw", "reaches")), 1)
        self.assertEqual(square_hits.count(("t.draw", "ruled_out")), 1)
        # `// do not export` must not strip `// codalu: implements Named`.
        obs = review.obligations()
        self.assertIn(("comments.Hidden.name", "comments.Named.name"), obs)
        # `static get mode` / `static set mode` preserve accessor kinds; `c.val! = 1` emits Write.
        outline = {
            (u["name"], u["kind"]) for u in review.outlines["accessors.ts"]["units"]
        }
        self.assertIn(("Cfg.mode", "get"), outline)
        self.assertIn(("Cfg.mode#2", "set"), outline)
        # Chained CJS `module.exports = require("./leaf")` + callable with attached `.helper`.
        self.assert_calls(review, "leaf.leafFn", [("cjs_use.runLeaf", "reaches")])
        self.assert_calls(review, "leaf.helperFn", [("cjs_use.runHelper", "reaches")])
