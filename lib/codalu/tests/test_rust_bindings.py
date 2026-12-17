"""Exercise Rust attributes, generated callbacks and embedded file dependencies.

All examples are parsed in disposable checkouts. No procedural macro runs.
They check that literal evidence survives a change and ambiguous cases stay
visible to the caller as gaps or uncertain sites.
"""

from scenario import Scenario


class Attributes(Scenario):
    """Verify uses spelled in macro attributes and their enclosing review units."""

    def test_serde_callbacks(self):
        """Keep every callback option distinct from a rename of a data field."""
        src = """fn one() -> i32 { 1 }
fn skip() {}
fn write() {}
fn read() {}
mod wire { pub fn serialize() {} pub fn deserialize() {} }
#[derive(Serialize, Deserialize)]
struct Config {
    #[serde(default = "one", skip_serializing_if = "skip")]
    retries: i32,
    #[serde(serialize_with = "write", deserialize_with = "read")]
    id: String,
    #[serde(with = "wire")]
    data: Vec<u8>,
    #[serde(rename = "one")]
    label: String,
}
#[derive(Deserialize)]
enum Mode { Custom { #[serde(default = "one")] attempts: i32 } }
"""
        names = ["one", "skip", "write", "read", "wire.serialize", "wire.deserialize"]
        targets = ["crate." + name for name in names]
        r = self.compare({"lib.rs": src}, {"lib.rs": src.replace("{ 1 }", "{ 2 }")}, targets)
        for target in targets:
            sites = r.sites(target, kind="macro", owner="crate.Config")
            self.assertEqual(len(sites), 1, (target, sites))
            self.assertEqual(sites[0]["answer"], "unknown")
            self.assertIn("serde(", sites[0]["reason"])
        self.assertTrue(r.sites("crate.one", owner="crate.Mode", answer="unknown"))

    def test_serde_conversion_and_remote_attrs(self):
        """Inspect serde from, try_from, into, and remote type paths while ignoring rename."""
        src = """struct RawConfig { v: u32 }
struct TryConfig { v: u32 }
struct OutConfig { v: u32 }
struct RemoteConfig { v: u32 }
#[derive(Serialize, Deserialize)]
#[serde(from = "RawConfig", into = "OutConfig")]
struct Wrapper {
    #[serde(rename = "RawConfig")]
    value: u32,
}
#[derive(Deserialize)]
#[serde(try_from = "TryConfig")]
struct Checked { value: u32 }
#[derive(Serialize, Deserialize)]
#[serde(remote = "RemoteConfig")]
struct Mirror { value: u32 }
"""
        r = self.compare(
            {"lib.rs": src},
            {"lib.rs": src.replace("v: u32", "v: u64", 1)},
            [
                "crate.RawConfig",
                "crate.TryConfig",
                "crate.OutConfig",
                "crate.RemoteConfig",
            ],
        )
        expected = [
            ("crate.RawConfig", "crate.Wrapper", "serde(from)"),
            ("crate.OutConfig", "crate.Wrapper", "serde(into)"),
            ("crate.TryConfig", "crate.Checked", "serde(try_from)"),
            ("crate.RemoteConfig", "crate.Mirror", "serde(remote)"),
        ]
        for target, owner, option in expected:
            sites = r.sites(target, kind="macro", owner=owner)
            self.assertEqual(len(sites), 1, (target, sites))
            self.assertEqual(sites[0]["answer"], "unknown")
            self.assertIn(option, sites[0]["reason"])

    def test_module_redirect(self):
        """An edit to a path can redirect a caller even when no function body changed."""
        files = {
            "main.rs": '#[path = "left.rs"] mod backend;\nfn run(){ backend::read(); }',
            "left.rs": "pub fn read() {}",
            "right.rs": "pub fn read() {}",
        }
        targets = ["crate.left.read", "crate.right.read"]
        r = self.compare(files, {"main.rs": files["main.rs"].replace("left", "right")}, targets)
        for name, old in zip(targets, [True, False], strict=True):
            self.assertIn(name, r.diff["candidates"])
            self.assertTrue(r.sites(name, old=old, owner="crate.run", answer="reaches"))
            self.assertTrue(r.sites(name, old=not old, owner="crate.run", answer="ruled_out"))

    def test_path_into_another_project(self):
        """Resolve an explicit test helper even without a Cargo dependency."""
        tgt = "shared::tests.data.read"
        files = {
            "shared/tests/data/mod.rs": "pub fn read() {}",
            "app/tests/load.rs": (
                '#[path="../../shared/tests/data/mod.rs"] mod sample;\n'
                "use sample::read;\nfn run(){ read(); }"
            ),
        }
        r = self.compare(
            files,
            {"shared/tests/data/mod.rs": "pub fn read() { return; }"},
            [tgt],
            settings={
                "projects": [
                    {"name": name, "root": name, "source_roots": [], "test_roots": ["tests"]}
                    for name in ["shared", "app"]
                ]
            },
        )
        self.assertTrue(r.sites(tgt, owner="app::tests.load.run", answer="reaches"))

    def test_inline_module_path(self):
        """Nested inline module paths start in the directory of their file module."""
        tgt = "crate.api.test.stub.send"
        files = {
            "lib.rs": "mod api;",
            "api.rs": 'mod test { #[path="stub.rs"] mod mock; fn run(){ mock::send(); } }',
            "api/test/stub.rs": "pub fn send() {}",
        }
        r = self.compare(files, {"api/test/stub.rs": "pub fn send() { return; }"}, [tgt])
        self.assertTrue(r.sites(tgt, owner="crate.api.test.run", answer="reaches"))

    def test_missing_module(self):
        """A missing module path produces a gap which a newly added overlay file can fill."""
        path = "helpers/stub.rs"
        tgt = "crate.helpers.stub.run"
        r = self.compare(
            {"lib.rs": f'#[path="{path}"] mod backend; fn test() {{ backend::run(); }}'},
            {path: "pub fn run() {}"},
            [tgt],
            gaps=["lib.rs"],
        )
        self.assertFalse(r.bindings[False]["coverage_gaps"])
        self.assertTrue(r.sites(tgt, owner="crate.test", answer="reaches"))


class TraitUses(Scenario):
    """Check inferred obligations where Rust syntax omits the method name."""

    def test_formatting_with_imported_names(self):
        """Two fmt implementations on one type must keep distinct obligations."""
        src = """struct Key;
impl Pretty for Key {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { Ok(()) }
}
impl std::fmt::Debug for Key {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { Ok(()) }
}
use std::fmt::Display as Pretty;
fn show(k: Key) { println!("{k}: {k:?}"); }
"""
        first, second = "crate.Key.fmt", "crate.Key.fmt#2"
        r = self.compare({"lib.rs": src}, {"lib.rs": src + "\n"}, [first, second])
        self.assertIn((first, "std.fmt.Display.fmt"), r.obligations())
        self.assertIn((second, "std.fmt.Debug.fmt"), r.obligations())
        for target in (first, second):
            self.assertFalse(r.sites(target))

    def test_local_trait(self):
        """A local Clone should still have callers and a project declaration."""
        src = """trait Clone { fn clone(&self); }
struct Mark;
impl Clone for Mark { fn clone(&self) {} }
fn run(x: Mark) { x.clone(); }
"""
        target = "crate.Mark.clone"
        r = self.compare({"lib.rs": src}, {"lib.rs": src + "\n"}, [target])
        self.assertIn((target, "crate.Clone.clone"), r.obligations())
        self.assertNotIn((target, "std.clone.Clone.clone"), r.obligations())
        self.assertTrue(r.sites(target, owner="crate.run", answer="reaches"))

    def test_operator_and_conversion(self):
        """Keep arithmetic and fallible conversion obligations without explicit method calls."""
        src = """use core::ops::Add;
struct Key(u32);
impl Add for Key {
    type Output = Self;
    fn add(self, rhs: Self) -> Self { Self(self.0 + rhs.0) }
}
impl TryFrom<i32> for Key {
    type Error = ();
    fn try_from(value: i32) -> Result<Self, ()> { Ok(Key(value as u32)) }
}
fn make(a: Key, b: i32) -> Result<Key, ()> { Ok(a + b.try_into()?) }
"""
        expected = {
            "crate.Key.add": "std.ops.Add.add",
            "crate.Key.try_from": "std.convert.TryFrom.try_from",
        }
        r = self.compare({"lib.rs": src}, {"lib.rs": src + "\n"}, list(expected))
        self.assertTrue(set(expected.items()) <= r.obligations())
        for name in expected:
            self.assertFalse(r.sites(name, owner="crate.make"))

    def test_future(self):
        """Awaiting a declared future can execute its poll body despite the external obligation."""
        src = """use std::future::Future;
struct Job;
impl Future for Job {
    type Output = ();
    fn poll(self: std::pin::Pin<&mut Self>, _: &mut std::task::Context<'_>) -> std::task::Poll<()> {
        std::task::Poll::Ready(())
    }
}
async fn run(job: Job) { job.await; }
"""
        target = "crate.Job.poll"
        r = self.compare({"lib.rs": src}, {"lib.rs": src + "\n"}, [target])
        self.assertIn((target, "std.future.Future.poll"), r.obligations())
        self.assertTrue(
            r.sites(target, kind="implicit", owner="crate.run", answer="reaches"), r.impact
        )

    def test_external_trait(self):
        """A known library contract can matter alongside direct calls to the method."""
        src = """use serde::Serialize;
struct Amount;
impl Serialize for Amount {
    fn serialize(&self) {}
}
fn explicit(a: Amount) { a.serialize(); }
"""
        target = "crate.Amount.serialize"
        r = self.compare({"lib.rs": src}, {"lib.rs": src + "\n"}, [target])
        self.assertIn((target, "serde.Serialize.serialize"), r.obligations())
        self.assertTrue(r.sites(target, owner="crate.explicit", answer="reaches"))

    def test_default_from_and_from_str_explicit_callers(self):
        """Default, From and FromStr keep std obligations while still reporting explicit callers."""
        src = """use std::str::FromStr;
struct Config(u32);
impl Default for Config {
    fn default() -> Self { Config(0) }
}
impl From<u32> for Config {
    fn from(v: u32) -> Self { Config(v) }
}
impl FromStr for Config {
    type Err = ();
    fn from_str(_s: &str) -> Result<Self, Self::Err> { Ok(Config(1)) }
}
fn boot() -> Config { Config::default() }
fn wrap(n: u32) -> Config { Config::from(n) }
fn parse(s: &str) -> Result<Config, ()> { Config::from_str(s) }
"""
        r = self.compare(
            {"lib.rs": src},
            {"lib.rs": src.replace("Config(0)", "Config(2)")},
            ["crate.Config.default", "crate.Config.from", "crate.Config.from_str"],
        )
        self.assertIn(("crate.Config.default", "std.default.Default.default"), r.obligations())
        self.assertIn(("crate.Config.from", "std.convert.From.from"), r.obligations())
        self.assertIn(("crate.Config.from_str", "std.str.FromStr.from_str"), r.obligations())
        self.assertTrue(r.sites("crate.Config.default", owner="crate.boot", answer="reaches"))
        self.assertTrue(r.sites("crate.Config.from", owner="crate.wrap", answer="reaches"))
        self.assertTrue(r.sites("crate.Config.from_str", owner="crate.parse", answer="reaches"))

    def test_alloc_serde_submodules_and_local_reexports(self):
        """Recognize alloc traits, serde ser/de paths, same-file re-exports, and safe std globs."""
        src = """use serde::ser::Serialize;
use serde::de::Deserialize;
use std::fmt as fmt_alias;
mod re { pub use std::fmt::Display; }
mod custom {
    pub trait Display {
        fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result;
    }
}
struct AllocStr;
impl alloc::string::ToString for AllocStr {
    fn to_string(&self) -> String { String::from("a") }
}
struct SerVal;
impl Serialize for SerVal { fn serialize(&self) {} }
struct DeVal;
impl Deserialize for DeVal { fn deserialize() {} }
struct Reexp;
impl re::Display for Reexp {
    fn fmt(&self, _f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { Ok(()) }
}
struct AliasFmt;
impl fmt_alias::Display for AliasFmt {
    fn fmt(&self, _f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { Ok(()) }
}
mod glob_ok {
    use std::fmt::*;
    pub struct GlobFmt;
    impl Display for GlobFmt {
        fn fmt(&self, _f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { Ok(()) }
    }
}
mod glob_mixed {
    use super::custom::*;
    use std::fmt::*;
    pub struct MixedFmt;
    impl Display for MixedFmt {
        fn fmt(&self, _f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { Ok(()) }
    }
}
"""
        targets = [
            "crate.AllocStr.to_string",
            "crate.SerVal.serialize",
            "crate.DeVal.deserialize",
            "crate.Reexp.fmt",
            "crate.AliasFmt.fmt",
            "crate.glob_ok.GlobFmt.fmt",
            "crate.glob_mixed.MixedFmt.fmt",
        ]
        r = self.compare({"lib.rs": src}, {"lib.rs": src + "\n"}, targets)
        obs = r.obligations()
        self.assertIn(("crate.AllocStr.to_string", "std.string.ToString.to_string"), obs)
        self.assertIn(("crate.SerVal.serialize", "serde.Serialize.serialize"), obs)
        self.assertIn(("crate.DeVal.deserialize", "serde.Deserialize.deserialize"), obs)
        self.assertIn(("crate.Reexp.fmt", "std.fmt.Display.fmt"), obs)
        self.assertIn(("crate.AliasFmt.fmt", "std.fmt.Display.fmt"), obs)
        self.assertIn(("crate.glob_ok.GlobFmt.fmt", "std.fmt.Display.fmt"), obs)
        self.assertNotIn(("crate.glob_mixed.MixedFmt.fmt", "std.fmt.Display.fmt"), obs)


class IncludedFiles(Scenario):
    """Separate the contents of an embedded file from a reference to a declaration."""

    def test_includes(self):
        """Both code and data includes depend on a file. Their effects are uncertain."""
        src = """include!("util.rs");
const SRC: &str = include_str!("util.rs");
const DATA: &[u8] = include_bytes!("util.rs");
"""
        target = "crate.util.help"
        r = self.compare(
            {"src/lib.rs": src, "src/util.rs": "fn help() {}"},
            {"src/util.rs": "fn help() { return; }"},
            [target],
        )
        self.assertEqual(
            [s["line"] for s in r.sites(target, kind="include", answer="unknown")], [1, 2, 3]
        )
        for site in r.sites(target, kind="include"):
            self.assertEqual(site["owner"], "crate")
            self.assertIn("src/util.rs", site["reason"])

    def test_computed_or_missing_code(self):
        """Flag unresolved code includes, even when another module has the requested name."""
        src = 'include!(concat!(env!("OUT_DIR"), "/generated.rs"));'
        r = self.compare(
            {"lib.rs": src, "model.rs": "pub fn run() {}"},
            {"lib.rs": 'include!("missing.rs");'},
            ["crate.model.run"],
            gaps=["lib.rs"],
        )
        self.assertIn("computed", r.bindings[True]["coverage_gaps"][0]["cause"])
        self.assertIn("not indexed", r.bindings[False]["coverage_gaps"][0]["cause"])
