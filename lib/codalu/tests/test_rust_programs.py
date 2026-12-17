"""Rust programs for comparing two snapshots, independent of Cargo and external crates.

Each test writes synthetic files into a temporary directory and compares four
local ``codalu`` workers without compiling or running fixture code. Root units
use the name ``crate``; file modules and inline modules both add a path
component.
"""

from scenario import Scenario


class RustProgram(Scenario):
    """Helpers for programs with one primary edit and unchanged callers."""

    def change(self, source, old, new, target, **options):
        """Replace one fragment in a library and compare all four indexing paths.

        Args:
            source: The original lib.rs source.
            old: Unique fragment before the edit.
            new: Replacement fragment.
            target: Qualified definition to query.
            options: Additional options for Scenario.compare.

        Returns:
            The before/after review of the library.
        """
        self.assertEqual(source.count(old), 1, old)
        return self.compare(
            {"lib.rs": source}, {"lib.rs": source.replace(old, new)}, [target], **options
        )

    def check_use(
        self,
        review,
        target,
        owner,
        *,
        answers=("reaches",),
        kinds=("call",),
        nested=False,
        old=False,
    ):
        """Require a use in the indicated unit, checking both kind and resolution.

        Args:
            review: A paired review.
            target: Qualified unit name.
            owner: Expected enclosing function, method or module.
            answers: Permitted answers for this particular use.
            kinds: Permitted use kinds, or an empty sequence to accept any kind.
            nested: A closure may have its own unit within the named owner.
            old: Inspect the original view.
        """
        sites = review.sites(target, old=old)
        matches = [
            s
            for s in sites
            if (s["owner"] == owner or (nested and s["owner"].startswith(owner + ".")))
            and (not kinds or s["kind"] in kinds)
        ]
        self.assertTrue(matches, (target, owner, kinds, sites))
        for site in matches:
            self.assertIn(site["answer"], answers, site)


class RustNames(RustProgram):
    """Look up definitions through crate paths, imports, lexical scopes and edits."""

    def test_macro_inputs(self):
        """Keep words in nested token groups and literals without asserting a macro runs them."""
        source = """fn save() -> bool { true }
macro_rules! persist { () => { save() } }
fn run() {
    assert!((save()));
    let _ignored = stringify!(save);
    let _literal = format!("🍌 save");
    let _comment = stringify!(/* save */ local);
    let _prose = "save";
    persist!();
}
"""
        target = "crate.save"
        result = self.change(source, "true", "false", target)
        sites = result.sites(target)
        self.assertEqual(
            [(s["line"], s["owner"], s["answer"], s["kind"]) for s in sites],
            [(2, "crate", "unknown", "macro")]
            + [(line, "crate.run", "unknown", "macro") for line in (4, 5, 6)],
        )
        for site in sites:
            span = source.replace("true", "false").encode()[site["start"] : site["end"]]
            self.assertEqual(span, b"save")

    def test_macro_alias(self):
        """A macro can consume a renamed import even when the target name is absent."""
        target = "crate.store.save"
        result = self.compare(
            {
                "src/store.rs": "pub fn save() -> i32 { 1 }",
                "src/lib.rs": (
                    "mod store; use store::save as send;\nfn run(){ assert_eq!(send(), 1); }"
                ),
            },
            {"src/store.rs": "pub fn save() -> i32 { 2 }"},
            [target],
        )
        self.assertEqual(result.answers(target, kind="macro"), {"crate.run": "unknown"})

    def test_dead_and_transitive_callers(self):
        """A dormant direct caller counts. Its own caller is a separate review hop."""
        source = """/// Round down to the nearest whole hour.
pub fn hours(minutes: u32) -> u32 { minutes / 60 }
fn archived_report() -> u32 { hours(119) }
pub fn bill(minutes: u32) -> u32 { hours(minutes) }
pub fn checkout() -> u32 { bill(79) }
"""
        target = "crate.hours"
        review = self.change(
            source, "Round down", "Round toward zero", target, inspect=["crate.bill"]
        )
        self.assert_calls(
            review, target, [("crate.archived_report", "reaches"), ("crate.bill", "reaches")]
        )
        self.assertIn(target, review.diff["candidates"])
        contracts = [
            d for row in review.callees["crate.bill"]["callees"] for d in row["definitions"]
        ]
        self.assertEqual([d["id"] for d in contracts], [target])
        self.assertIn("Round toward zero", contracts[0]["unit"]["doc"])

    def test_main_and_same_named_functions(self):
        """A different module's save is an auditable exclusion, including in a binary."""
        files = {
            "src/main.rs": """mod local;
mod remote;
fn backup() { crate::remote::save(); }
fn main() { local::save(); backup(); }
""",
            "src/local.rs": "pub fn save() {}",
            "src/remote.rs": "pub fn save() {}",
        }
        target = "crate.remote.save"
        review = self.compare(
            files, {"src/remote.rs": "pub fn save() { let _logged = true; }"}, [target]
        )
        self.assert_calls(
            review, target, [("crate.backup", "reaches"), ("crate.main", "ruled_out")]
        )

    def test_module_path_and_local_value_use_separate_namespaces(self):
        """Compile-time paths survive a same-name value in all four temporary workers.

        The grouped import binds the module as codec. Only the dotted call
        dispatches on the local value. No fixture code runs.
        """
        files = {
            "src/lib.rs": "mod codec; mod client;",
            "src/codec.rs": "pub fn encode() -> i32 { 1 }",
            "src/client.rs": """use crate::codec::{self};
struct Other;
impl Other { fn encode(&self) -> i32 { 3 } }
pub fn call() -> i32 {
    let codec = Other;
    codec::encode() + codec.encode()
}
""",
        }
        target = "crate.codec.encode"
        method = "crate.client.Other.encode"
        owner = "crate.client.call"
        review = self.compare(
            files,
            {"src/codec.rs": "pub fn encode() -> i32 { 2 }"},
            [target, method],
            inspect=[owner],
        )
        for name, expected in [
            (target, ["reaches", "ruled_out"]),
            (method, ["ruled_out", "reaches"]),
        ]:
            calls = review.sites(name, owner=owner, kind="call")
            self.assertEqual([site["answer"] for site in calls], expected)
        callees = review.callees[owner]["callees"]
        self.assertEqual(
            [[d["id"] for d in site["definitions"]] for site in callees], [[target], [method]]
        )

    def test_grouped_use_with_module_alias(self):
        """Both a renamed function and a renamed module expose the same function."""
        files = {
            "lib.rs": """mod counts;
use crate::counts::{self as ops, next as advance, previous};
pub fn pair(x: i32) -> (i32,i32) { (ops::next(x), advance(previous(x))) }
""",
            "counts.rs": """pub fn next(x: i32) -> i32 { x+1 }
pub fn previous(x: i32) -> i32 { x-1 }
""",
        }
        target = "crate.counts.next"
        review = self.compare(
            files, {"counts.rs": files["counts.rs"].replace("+1", "+2")}, [target]
        )
        self.assert_calls(review, target, [("crate.pair", "reaches"), ("crate.pair", "reaches")])
        self.check_use(review, target, "crate", kinds=("import",))

    def test_swapped_reexport(self):
        """The dispatcher changes destination even though both endpoints stay put."""
        files = {
            "src/lib.rs": """mod local;
mod remote;
pub mod facade;
use facade::publish as send;
pub fn backup() { send() }
""",
            "src/local.rs": "pub fn store() {}",
            "src/remote.rs": "pub fn store() {}",
            "src/facade.rs": "pub use crate::local::store as publish;",
        }
        left, right = "crate.local.store", "crate.remote.store"
        review = self.compare(
            files, {"src/facade.rs": "pub use crate::remote::store as publish;"}, [left, right]
        )
        self.assertTrue({left, right}.issubset(review.diff["candidates"]))
        self.check_use(review, left, "crate.backup", old=True)
        self.check_use(review, right, "crate.backup")
        self.assertFalse(review.sites(left, owner="crate.backup", answer="reaches"))
        self.assertFalse(review.sites(right, owner="crate.backup", answer="reaches", old=True))

    def test_super_in_directory_module(self):
        """A mod.rs and its child resolve super without an extra mod component."""
        files = {
            "src/lib.rs": "pub mod reports;",
            "src/reports/mod.rs": """pub mod weekly;
pub fn limit() -> usize { 8 }
""",
            "src/reports/weekly.rs": """use super::limit as max_rows;
pub fn count(n:usize) -> usize { n.min(max_rows()) }
pub fn default_count() -> usize { super::limit() }
""",
        }
        target = "crate.reports.limit"
        review = self.compare(
            files, {"src/reports/mod.rs": files["src/reports/mod.rs"].replace("8", "4")}, [target]
        )
        self.assert_calls(
            review,
            target,
            [
                ("crate.reports.weekly.count", "reaches"),
                ("crate.reports.weekly.default_count", "reaches"),
            ],
        )

    def test_inline_module_with_glob(self):
        """A glob resolving into a visible project module cannot hide a call."""
        source = """mod io {
    pub fn flush() -> bool { true }
}
mod background {
    use super::io::*;
    pub fn run() -> bool { flush() }
}
"""
        target = "crate.io.flush"
        review = self.change(source, "true", "false", target)
        self.check_use(review, target, "crate.background.run", answers=("reaches", "unknown"))

    def test_shadowed_item(self):
        """A block-local item shadows the crate function for just that block."""
        source = """fn score(n:i32) -> i32 { n+1 }
fn rank(n:i32) -> i32 {
    fn score(x:i32) -> i32 { -x }
    score(n)
}
fn regular(n:i32) -> i32 { score(n) }
"""
        target = "crate.score"
        review = self.change(source, "n+1", "n+2", target)
        self.assert_calls(
            review, target, [("crate.rank", "ruled_out"), ("crate.regular", "reaches")]
        )

    def test_rename_keeps_both_destinations(self):
        """A renamed function is one removal and one addition in changes."""
        old = """pub fn publish() {}
pub fn run() { publish() }
"""
        left, right = "crate.publish", "crate.notify"
        review = self.compare(
            {"lib.rs": old}, {"lib.rs": old.replace("publish", "notify")}, [left, right]
        )
        changes = {u["id"]: u for u in review.diff["units"]}
        self.assertIsNone(changes[left]["new"])
        self.assertIsNone(changes[right]["old"])
        self.check_use(review, left, "crate.run", old=True)
        self.check_use(review, right, "crate.run")

    def test_scope_retains_declarations(self):
        """A module outside judgement scope resolves a reviewed import."""
        files = {
            "lib.rs": "mod backend;\nmod screens;\nfn housekeeping() { backend::clear() }",
            "backend.rs": "pub fn clear() {}",
            "screens.rs": "use crate::backend;\npub fn reload() { backend::clear() }",
        }
        target = "crate.backend.clear"
        review = self.compare(
            files,
            {"backend.rs": "pub fn clear() { let _expired = 3; }"},
            [target],
            settings={"judgement": ["screens.rs"]},
        )
        self.assert_calls(review, target, [("crate.screens.reload", "reaches")])
        self.assertEqual({s["path"] for s in review.sites(target)}, {"screens.rs"})

    def test_utf8_and_prose(self):
        """A multibyte prefix affects byte offsets. Docs and bare strings are not uses."""
        source = """fn count(text: &str) -> usize { text.len() }
/// The count unit above estimates bytes.
fn report() -> usize {
    // Try count later.
    let café = "count";
    count(café)
}
"""
        target = "crate.count"
        review = self.change(source, "text.len()", "text.chars().count()", target)
        calls = review.sites(target, owner="crate.report")
        self.assertEqual([(s["answer"], s["kind"]) for s in calls], [("reaches", "call")])
        data = (self.root / "lib.rs").read_bytes()
        self.assertIn(b"count", data[calls[0]["start"] : calls[0]["end"]])

    def test_broken_file_adds_only_caller(self):
        """A syntax error retains current token candidates and a coverage gap."""
        files = {"lib.rs": "mod page;\npub fn refresh() {}", "page.rs": "pub fn preview() {}"}
        target = "crate.refresh"
        review = self.compare(
            files, {"page.rs": "pub fn preview() { crate::refresh("}, [target], gaps=["page.rs"]
        )
        self.assertEqual(review.sites(target, old=True), [])
        self.assertIn("unknown", [s["answer"] for s in review.sites(target, path="page.rs")])


class RustTypes(RustProgram):
    """Follow concrete receiver types and the declarations that bind implementations."""

    def test_struct_literal(self):
        """Named fields construct the struct. An argument type only annotates it."""
        source = """struct Label { id: u32 }
fn make(id: u32) -> Label { Label { id } }
fn read(label: &Label) -> u32 { label.id }
"""
        target = "crate.Label"
        review = self.change(
            source,
            "struct Label",
            "/// An identifier stable for this session.\nstruct Label",
            target,
        )
        self.check_use(review, target, "crate.make", kinds=("construct",))
        self.assertEqual(review.sites(target, owner="crate.read"), [])

    def test_tuple_constructor_through_alias(self):
        """Track an imported tuple struct as a constructor and a function item."""
        source = """mod ids { pub struct Row(pub u32); }
use crate::ids::Row as Key;
fn single() -> Key { Key(17) }
fn collect(rows: &[u32]) -> Vec<Key> { rows.iter().copied().map(Key).collect() }
"""
        target = "crate.ids.Row"
        review = self.change(
            source, "pub struct Row", "/// Index in the page.\npub struct Row", target
        )
        self.check_use(review, target, "crate.single", kinds=("construct",))
        self.check_use(review, target, "crate.collect", kinds=("reference",))

    def test_same_named_inherent_methods(self):
        """Distinct nominal structs with the same method have separate callers."""
        source = """struct Message;
struct Buffer;
impl Message {
    fn clear(&self) -> bool { true }
    fn reset(&self) -> bool { self.clear() }
}
impl Buffer { fn clear(&self) -> bool { false } }
fn display(m: &Message) -> bool { m.clear() }
fn cleanup(b: &Buffer) -> bool { b.clear() }
fn twice(m: &&Message) -> bool { m.clear() }
"""
        target = "crate.Message.clear"
        review = self.change(source, "true", "false", target)
        self.assert_calls(
            review,
            target,
            [
                ("crate.Message.reset", "reaches"),
                ("crate.display", "reaches"),
                ("crate.cleanup", "ruled_out"),
                ("crate.twice", "reaches"),
            ],
        )
        self.assertFalse(any(target in pair for pair in review.obligations()))

    def test_associated_function_and_self(self):
        """Self::new inside an impl and Type::new outside both name the factory."""
        source = """struct Window { size: usize }
impl Window {
    fn new(size: usize) -> Self { Self { size } }
    fn empty() -> Self { Self::new(0) }
}
fn standard() -> Window { Window::new(8) }
"""
        target = "crate.Window.new"
        review = self.change(source, "Self { size }", "Self { size: size.max(1) }", target)
        self.assert_calls(
            review,
            target,
            [("crate.Window.empty", "reaches"), ("crate.standard", "reaches")],
            kinds=("call", "construct"),
        )

    def test_field_through_borrow(self):
        """A call through self reaches the declared type of a field."""
        source = """struct Track;
impl Track { fn duration(&self) -> u64 { 1000 } }
struct Album { first: Track }
impl Album { fn start(&self) -> u64 { self.first.duration() } }
fn display(album: &Album) -> u64 { album.first.duration() }
"""
        target = "crate.Track.duration"
        review = self.change(source, "1000", "1500", target)
        self.assert_calls(
            review, target, [("crate.Album.start", "reaches"), ("crate.display", "reaches")]
        )

    def test_return_chain(self):
        """The return types of a function and method link three calls."""
        source = """struct Document;
struct Section;
fn open() -> Document { Document }
impl Document { fn current(&self) -> Section { Section } }
impl Section { fn lines(&self) -> usize { 10 } }
fn render() -> usize { open().current().lines() }
"""
        targets = ["crate.open", "crate.Document.current", "crate.Section.lines"]
        review = self.compare(
            {"lib.rs": source},
            {"lib.rs": source.replace("10", "20")},
            targets,
            inspect=["crate.render"],
        )
        for target in targets:
            self.check_use(review, target, "crate.render")
        found = {
            d["id"] for c in review.callees["crate.render"]["callees"] for d in c["definitions"]
        }
        self.assertEqual(found, set(targets))

    def test_type_alias_changes_the_receiver(self):
        """The same source call can reach a different method after an alias edit."""
        source = """struct Local;
struct Remote;
impl Local { fn save(&self) {} }
impl Remote { fn save(&self) {} }
type Active = Local;
fn backup(store: &Active) { store.save() }
"""
        left, right = "crate.Local.save", "crate.Remote.save"
        review = self.compare(
            {"lib.rs": source}, {"lib.rs": source.replace("= Local;", "= Remote;")}, [left, right]
        )
        self.check_use(review, left, "crate.backup", old=True)
        self.check_use(review, right, "crate.backup")
        self.assertTrue(review.diff["bindings"])

    def test_trait_dispatch(self):
        """A concrete method, trait object and generic argument expose different contracts."""
        source = """trait Draw {
    /// Draw on the current page.
    fn draw(&self);
}
struct Circle;
impl Draw for Circle { fn draw(&self) {} }
fn direct(x: &Circle) { x.draw() }
fn object(x: &dyn Draw) { x.draw() }
fn bound<T: Draw>(x: T) { x.draw() }
fn bound_static<T: Draw>(x: T) where T: 'static { x.draw() }
fn opaque(x: impl Draw) { x.draw() }
fn qualified<T>(x: &T) where T: Draw { x.draw() }
"""
        target = "crate.Circle.draw"
        review = self.change(
            source, "fn draw(&self) {}", "fn draw(&self) { let _page = 1; }", target
        )
        self.assertIn((target, "crate.Draw.draw"), review.obligations())
        self.assert_calls(
            review,
            target,
            [
                ("crate.direct", "reaches"),
                ("crate.object", "covered"),
                ("crate.bound", "covered"),
                ("crate.bound_static", "covered"),
                ("crate.opaque", "covered"),
                ("crate.qualified", "covered"),
            ],
        )

    def test_trait_declaration_changes(self):
        """A revised promise requires every unchanged explicit implementation."""
        source = """pub trait Flush {
    /// Empty buffered entries.
    fn flush(&mut self);
}
pub struct Memory;
pub struct Disk;
impl Flush for Memory { fn flush(&mut self) {} }
impl Flush for Disk { fn flush(&mut self) {} }
pub struct View;
impl View { pub fn flush(&mut self) {} }
"""
        target = "crate.Flush.flush"
        review = self.change(
            source, "Empty buffered entries.", "Publish and empty buffered entries.", target
        )
        for old in (True, False):
            version = review.impact["old" if old else "view"]
            pairs = {
                (o["implementation"], o["declaration"])
                for o in review.impact["obligations"]
                if o["view"] == version and o["declaration"] == target
            }
            self.assertEqual(pairs, {("crate.Memory.flush", target), ("crate.Disk.flush", target)})
        self.assertIn(target, review.diff["candidates"])

    def test_switch_implemented_trait(self):
        """Only the impl line changes. Contract bindings must follow the new trait."""
        source = """trait Persist { fn run(&self); }
trait Preview { fn run(&self); }
struct Job;
impl Persist for Job { fn run(&self) {} }
fn save(x: &dyn Persist) { x.run() }
fn show(x: &dyn Preview) { x.run() }
"""
        target = "crate.Job.run"
        review = self.change(source, "impl Persist", "impl Preview", target)
        self.assertIn((target, "crate.Persist.run"), review.obligations(old=True))
        self.assertIn((target, "crate.Preview.run"), review.obligations())
        self.assertEqual(
            {o["declaration"] for o in review.diff["removed_obligations"]}, {"crate.Persist.run"}
        )
        self.assertEqual(
            {o["declaration"] for o in review.diff["added_obligations"]}, {"crate.Preview.run"}
        )
        self.check_use(review, target, "crate.save", old=True, answers=("covered",))
        self.check_use(review, target, "crate.show", answers=("covered",))

    def test_supertrait(self):
        """A subtrait receiver exposes the method inherited from its supertrait."""
        source = """trait Draw { fn draw(&self); }
trait Icon: Draw { fn key(&self) -> u8; }
struct Save;
impl Draw for Save { fn draw(&self) {} }
impl Icon for Save { fn key(&self) -> u8 { 1 } }
fn preview(x: &dyn Icon) { x.draw() }
"""
        target = "crate.Save.draw"
        review = self.change(
            source, "fn draw(&self) {}", "fn draw(&self) { let _color = 4; }", target
        )
        self.assertIn((target, "crate.Draw.draw"), review.obligations())
        self.check_use(review, target, "crate.preview", answers=("covered",))

    def test_default_method(self):
        """An empty impl inherits the trait's provided body."""
        source = """trait Limit { fn size(&self) -> usize { 8 } }
struct Defaults;
impl Limit for Defaults {}
fn use_default(x: &Defaults) -> usize { x.size() }
"""
        target = "crate.Limit.size"
        review = self.change(source, "8", "16", target)
        self.check_use(review, target, "crate.use_default")
        self.assertNotIn(("crate.Defaults.size", target), review.obligations())

    def test_fully_qualified_call(self):
        """Explicitly choosing an implementation is a concrete use."""
        source = """trait Label { fn text(&self) -> &'static str; }
struct Title;
impl Label for Title { fn text(&self) -> &'static str { "heading" } }
fn render(x: &Title) -> &'static str { <Title as Label>::text(x) }
"""
        target = "crate.Title.text"
        review = self.change(source, "heading", "caption", target)
        self.check_use(review, target, "crate.render")
        self.assertIn((target, "crate.Label.text"), review.obligations())

    def test_trait_only_method_and_unrelated_method(self):
        """A same-named method on an unrelated type does not create a trait obligation."""
        source = """trait Inspect { fn inspect(&self); }
struct Catalog;
struct Receipt;
impl Inspect for Catalog { fn inspect(&self) {} }
impl Receipt { fn inspect(&self) {} }
fn debug(r: &Receipt) { r.inspect() }
fn render(x: &dyn Inspect) { x.inspect() }
"""
        target = "crate.Catalog.inspect"
        review = self.change(
            source,
            "for Catalog { fn inspect(&self) {}",
            "for Catalog { fn inspect(&self) { let _done = true; }",
            target,
        )
        self.assert_calls(
            review, target, [("crate.debug", "ruled_out"), ("crate.render", "covered")]
        )
        self.assertNotIn(("crate.Receipt.inspect", "crate.Inspect.inspect"), review.obligations())

    def test_non_path_impl_blocks(self):
        """Reference, smart-pointer and generic impl blocks attach to their underlying types."""
        source = """trait Draw { fn draw(&self); }
struct Circle;
struct Square;
struct Wrapper<T> { inner: T }
impl Draw for &Circle { fn draw(&self) {} }
impl Draw for Box<Square> { fn draw(&self) {} }
impl<T: Draw> Wrapper<T> {
    fn show(&self) { self.inner.draw(); }
}
fn direct_circle(c: &Circle) { c.draw(); }
fn direct_square(s: Box<Square>) { s.draw(); }
fn via_trait(d: &dyn Draw) { d.draw(); }
"""
        review = self.compare(
            {"lib.rs": source},
            {"lib.rs": source.replace("fn draw(&self) {}", "fn draw(&self) { return; }", 1)},
            ["crate.Circle.draw", "crate.Square.draw"],
        )
        self.assertIn(("crate.Circle.draw", "crate.Draw.draw"), review.obligations())
        self.assertIn(("crate.Square.draw", "crate.Draw.draw"), review.obligations())
        self.assert_calls(
            review,
            "crate.Circle.draw",
            [
                ("crate.direct_circle", "reaches"),
                ("crate.direct_square", "ruled_out"),
                ("crate.via_trait", "covered"),
                ("crate.Wrapper.show", "covered"),
            ],
        )
        self.assert_calls(
            review,
            "crate.Square.draw",
            [
                ("crate.direct_circle", "ruled_out"),
                ("crate.direct_square", "reaches"),
                ("crate.via_trait", "covered"),
                ("crate.Wrapper.show", "covered"),
            ],
        )

    def test_blanket_impl_bounded_and_unbounded(self):
        """Bounded blanket impls reach matching types; unbounded ones disclose a gap."""
        source = """trait Render { fn render(&self); }
trait Helper { fn help(&self); }
struct Circle;
struct Plain;
impl Render for Circle { fn render(&self) {} }
impl Plain { fn help(&self) {} }
impl<T: Render> Helper for T { fn help(&self) {} }
fn use_circle(c: &Circle) { c.help(); }
fn use_plain(p: &Plain) { p.help(); }
fn use_helper(h: &dyn Helper) { h.help(); }
"""
        review = self.change(
            source,
            "for T { fn help(&self) {}",
            "for T { fn help(&self) { return; }",
            "crate.T.help",
        )
        self.assertIn(("crate.T.help", "crate.Helper.help"), review.obligations())
        self.assert_calls(
            review,
            "crate.T.help",
            [
                ("crate.use_circle", "reaches"),
                ("crate.use_plain", "ruled_out"),
                ("crate.use_helper", "covered"),
            ],
        )
        unbounded = """trait Fallback { fn fallback(&self); }
impl<T> Fallback for T { fn fallback(&self) {} }
"""
        gap_review = self.compare(
            {"lib.rs": unbounded},
            {"lib.rs": unbounded.replace("{}", "{ return; }")},
            ["crate.T.fallback"],
            gaps=["lib.rs"],
        )
        self.assertTrue(gap_review.bindings[False]["coverage_gaps"])

    def test_multi_trait_ufcs_same_file_and_cross_file(self):
        """UFCS `<X as B>::run` and trait dispatch keep same-named trait impls distinct."""
        source = """trait A { fn run(&self); }
trait B { fn run(&self); }
struct Worker;
impl A for Worker { fn run(&self) {} }
impl B for Worker { fn run(&self) {} }
fn call_a(w: &Worker) { <Worker as A>::run(w); }
fn call_b(w: &Worker) { <Worker as B>::run(w); }
fn via_a(x: &dyn A) { x.run(); }
fn via_b(x: &dyn B) { x.run(); }
fn generic_b<T: A + B>(x: &T) { <T as B>::run(x); }
"""
        impl_a = "crate.Worker.run"
        impl_b = "crate.Worker.run#2"
        review = self.compare(
            {"lib.rs": source},
            {"lib.rs": source.replace("impl B for Worker { fn run(&self) {} }",
                                      "impl B for Worker { fn run(&self) { return; } }")},
            [impl_a, impl_b],
        )
        self.assertIn((impl_a, "crate.A.run"), review.obligations())
        self.assertNotIn((impl_a, "crate.B.run"), review.obligations())
        self.assertIn((impl_b, "crate.B.run"), review.obligations())
        self.assertNotIn((impl_b, "crate.A.run"), review.obligations())
        self.assert_calls(
            review,
            impl_a,
            [
                ("crate.call_a", "reaches"),
                ("crate.call_b", "ruled_out"),
                ("crate.via_a", "covered"),
                ("crate.via_b", "ruled_out"),
                ("crate.generic_b", "ruled_out"),
            ],
        )
        self.assert_calls(
            review,
            impl_b,
            [
                ("crate.call_a", "ruled_out"),
                ("crate.call_b", "reaches"),
                ("crate.via_a", "ruled_out"),
                ("crate.via_b", "covered"),
                ("crate.generic_b", "covered"),
            ],
        )
        # Cross-file split of the two trait impls must also disambiguate with zero gaps.
        files = {
            "lib.rs": (
                "mod model;\nmod a;\nmod b;\n"
                "use model::{A, B, Worker};\n"
                "fn call_a(w: &Worker) { <Worker as A>::run(w); }\n"
                "fn call_b(w: &Worker) { <Worker as B>::run(w); }\n"
            ),
            "model.rs": (
                "pub trait A { fn run(&self); }\n"
                "pub trait B { fn run(&self); }\n"
                "pub struct Worker;\n"
            ),
            "a.rs": "use crate::model::{A, Worker};\nimpl A for Worker { fn run(&self) {} }\n",
            "b.rs": "use crate::model::{B, Worker};\nimpl B for Worker { fn run(&self) {} }\n",
        }
        cross = self.compare(
            files,
            {"b.rs": files["b.rs"].replace("{}", "{ return; }")},
            ["crate.a.Worker.run", "crate.b.Worker.run"],
        )
        self.assert_calls(
            cross,
            "crate.a.Worker.run",
            [("crate.call_a", "reaches"), ("crate.call_b", "ruled_out")],
        )
        self.assert_calls(
            cross,
            "crate.b.Worker.run",
            [("crate.call_a", "ruled_out"), ("crate.call_b", "reaches")],
        )
