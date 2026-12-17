"""Counterexamples to excluding callers on incomplete evidence.

Each project exercises both snapshots, including reconstructing the old
one after a restart. Source is input to the index and is never executed.
"""

from scenario import Scenario

DRAWABLE = """from typing import Protocol, TypeVar
class Drawable(Protocol):
    def draw(self) -> None: ...
class Circle:
    def draw(self) -> None: pass
"""


class StructuralDispatch(Scenario):
    """Distinguish an unwitnessed hand-over from an impossible dispatch."""

    def test_dataclass_keeps_the_last_witness(self):
        """Removing a direct call leaves the transfer through Frame's generated initializer."""
        after = (
            DRAWABLE
            + """from dataclasses import dataclass
@dataclass
class Frame:
    item: Drawable
def show(d: Drawable): d.draw()
def render(f: Frame): f.item.draw()
def main(): render(Frame(Circle()))
"""
        )
        target = "m.Circle.draw"
        r = self.compare({"m.py": after + "show(Circle())\n"}, {"m.py": after}, [target])
        self.assertEqual(r.diff["removed_obligations"], [])
        for old, count in [(True, 2), (False, 1)]:
            (obligation,) = r.bindings[old]["obligations"]
            self.assertEqual(obligation["implementation"], target)
            self.assertEqual(obligation["declaration"], "m.Drawable.draw")
            self.assertEqual(len(obligation["witnesses"]), count)
            self.assertEqual(
                r.answers(target, old=old, kind="call"),
                {"m.show": "covered", "m.render": "covered"},
            )

    def test_generated_fields_and_factory(self):
        """Use inherited and keyword-only fields, then switch to a default factory.

        An excluded field mustn't consume the first positional argument.
        """
        common = (
            DRAWABLE
            + """from dataclasses import dataclass as record, field
@record
class Base:
    unused: int = field(init=False)
    name: str
@record
class Frame(Base):
"""
        )
        before = common + "    item: Drawable = field(kw_only=True)\nFrame('a', item=Circle())\n"
        after = common + "    item: Drawable = field(default_factory=Circle)\nFrame('a')\n"
        target = "m.Circle.draw"
        r = self.compare({"m.py": before}, {"m.py": after}, [target])
        for old in (True, False):
            self.assertEqual(r.obligations(old=old), {(target, "m.Drawable.draw")})

    def test_indirect_inputs(self):
        """Generated constructors, untyped receivers and aliases can supply a protocol."""
        for code, expr in [
            (
                """from dataclasses import dataclass
@dataclass
class Frame:
    item: Drawable
def run(f: Frame): f.item.draw()
run(Frame(Circle()))
""",
                "f.item.draw",
            ),
            (
                """class Screen:
    def run(self, d: Drawable): d.draw()
def main(s): s.run(Circle())
""",
                "d.draw",
            ),
            (
                """def run(d: Drawable): d.draw()
def main():
    emit = run
    emit(Circle())
""",
                "d.draw",
            ),
        ]:
            with self.subTest(code=code):
                target = "m.Circle.draw"
                before = DRAWABLE + code
                after = before.replace("pass", "return None")
                r = self.compare({"m.py": before}, {"m.py": after}, [target])
                for old in (True, False):
                    (site,) = r.sites(target, expression=expr, old=old)
                    self.assertEqual(site["answer"], "covered")
                    self.assertIn((target, "m.Drawable.draw"), r.obligations(old=old))

    def test_bound_and_default(self):
        """A type variable's bound and a parameter default can both witness a contract."""
        before = (
            DRAWABLE
            + """T = TypeVar("T", bound=Drawable)
def run(d: T): d.draw()
run(Circle())
"""
        )
        after = (
            DRAWABLE
            + """def run(d: Drawable = Circle()): d.draw()
"""
        )
        target = "m.Circle.draw"
        r = self.compare({"m.py": before}, {"m.py": after}, [target])
        for old in (True, False):
            self.assertEqual(r.obligations(old=old), {(target, "m.Drawable.draw")})
            self.assert_calls(r, target, [("m.run", "covered")], old=old)
        self.assertEqual(r.diff["removed_obligations"], [])

    def test_typescript_object(self):
        """A typed object-literal field witnesses an interface even after the direct call goes."""
        before = """interface Drawable { draw():void }
class Circle { draw() {} }
function run(d:Drawable) { d.draw() }
const frame: {item: Drawable} = {item: new Circle()}
run(frame.item)
"""
        target = "m.Circle.draw"
        r = self.compare(
            {"m.ts": before}, {"m.ts": before.replace("run(frame.item)", "")}, [target]
        )
        for old in (True, False):
            (site,) = r.sites(target, expression="d.draw", old=old)
            self.assertEqual(site["answer"], "covered")
            self.assertIn((target, "m.Drawable.draw"), r.obligations(old=old))


class AlternativeBindings(Scenario):
    """Keep the source of a conditional or reformatted call visible."""

    def test_duplicate_member(self):
        """The first definition in source order cannot exclude its alternative."""
        before = """class Platform:
    if cond:
        def check(self): return 1
    else:
        def check(self): return 2
def run(p: Platform): return p.check()
"""
        second = "m.Platform.check#2"
        r = self.compare(
            {"m.py": before}, {"m.py": before.replace("return 2", "return 3")}, [second]
        )
        for old in (True, False):
            self.assert_calls(r, second, [("m.run", "unknown")], old=old)

    def test_duplicate_member_through_base(self):
        """A conditional override called through a base class is covered, not ruled out."""
        before = """class Base:
    def check(self): return 0
class Platform(Base):
    if cond:
        def check(self): return 1
    else:
        def check(self): return 2
def run(b: Base): return b.check()
"""
        second = "m.Platform.check#2"
        r = self.compare(
            {"m.py": before}, {"m.py": before.replace("return 2", "return 3")}, [second]
        )
        for old in (True, False):
            self.assert_calls(r, second, [("m.run", "covered")], old=old)
            self.assertIn((second, "m.Base.check"), r.obligations(old=old))

    def test_null_only_receiver_and_global_nonlocal(self):
        """Null-only field evidence stays unknown; global/nonlocal assignments resolve."""
        source = """class Mailer:
    def send(self): return 1
class Square:
    def send(self): return 2
class Job:
    def __init__(self):
        self.mail = None
    def run(self):
        return self.mail.send()
def typed_opt(x: Square | None):
    return x.send()
_client = None
def init_global():
    global _client
    _client = Mailer()
def use_global():
    return _client.send()
def use_nonlocal():
    holder = None
    def init():
        nonlocal holder
        holder = Mailer()
    init()
    return holder.send()
"""
        target = "m.Mailer.send"
        r = self.compare(
            {"m.py": source}, {"m.py": source.replace("return 1", "return 9")}, [target]
        )
        self.assertEqual(
            r.answers(target, kind="call"),
            {
                "m.Job.run": "unknown",
                "m.typed_opt": "ruled_out",
                "m.use_global": "reaches",
                "m.use_nonlocal": "reaches",
            },
        )

    def test_optional_import(self):
        """An import and its fallback remain candidates through a renamed re-export."""
        files = {
            "fast.py": "def save(): pass",
            "m.py": """try: from fast import save
except ImportError:
    def save(): pass
def run(): save()
""",
            "client.py": "from m import save as publish\ndef go(): publish()",
        }
        local, external = "m.save", "fast.save"
        r = self.compare(
            files,
            {"m.py": files["m.py"].replace("pass", "return 1")},
            [local, external],
            gaps={"m.py"},
        )
        for target in (local, external):
            for old in (True, False):
                self.assert_calls(
                    r, target, [("m.run", "unknown"), ("client.go", "unknown")], old=old
                )

    def test_spaced_members(self):
        """A comment or line break after a dot changes the evidence span only."""
        files = {
            "m.py": DRAWABLE + "def run(c:Circle): return (c.draw(), c.draw)",
            "screen.ts": """class Circle { draw() {} }
function run(c:Circle) { return [c.draw(), c.draw] }""",
        }
        edits = {
            "m.py": files["m.py"].replace("c.draw", "c. # pick\n  draw"),
            "screen.ts": files["screen.ts"].replace("c.draw", "c?. /* pick */\n  draw"),
        }
        targets = {"m.py": "m.Circle.draw", "screen.ts": "screen.Circle.draw"}
        r = self.compare(files, edits, list(targets.values()))
        for name, target in targets.items():
            for old in (True, False):
                for kind in ("call", "read"):
                    (site,) = r.sites(target, path=name, kind=kind, old=old)
                    self.assertEqual(site["answer"], "reaches")
                    self.assertEqual(site["end_line"] - site["line"], 0 if old else 1)


class RustDispatch(Scenario):
    """Resolve a method at its type even when its source belongs to another module."""

    def test_trait_path(self):
        """A trait-qualified call can select the implementation of its first argument."""
        source = """struct Circle;
trait Render { fn draw(&self); }
impl Render for Circle { fn draw(&self) {} }
fn run(c: &Circle) { Render::draw(c); <Circle as Render>::draw(c); }
"""
        target = "crate.Circle.draw"
        r = self.compare(
            {"lib.rs": source}, {"lib.rs": source.replace("{}", "{ return; }")}, [target]
        )
        for old in (True, False):
            self.assert_calls(
                r, target, [("crate.run", "covered"), ("crate.run", "reaches")], old=old
            )

    def test_separate_impl(self):
        """Link both kinds of impl through imports and update the contract on a move."""
        files = {
            "lib.rs": """mod render; mod types;
use types::Circle;
pub trait Render { fn draw(&self); }
fn run(x: &Circle){ x.draw(); x.reset(); Circle::reset(x); }
fn print(x: &dyn Render){ x.draw(); }
""",
            "types.rs": "pub struct Circle;",
            "render.rs": """use crate::{types::Circle as Shape, Render};
impl Render for Shape { fn draw(&self) {} }
impl Shape { pub fn reset(&self) {} }
""",
        }
        decl = "crate.Render.draw"
        method, reset = "crate.render.Shape.draw", "crate.render.Shape.reset"
        direct, new_reset = "crate.types.Circle.draw", "crate.types.Circle.reset"
        edits = {
            "render.rs": "",
            "types.rs": files["types.rs"]
            + "\nuse crate::Render;\n"
            + files["render.rs"].split("\n", 1)[1].replace("Shape", "Circle"),
        }
        r = self.compare(
            files | edits,
            {name: files[name] for name in edits},
            [decl, method, reset, direct, new_reset],
            inspect=["crate.run"],
        )
        self.assertCountEqual(
            [d["id"] for call in r.callees["crate.run"]["callees"] for d in call["definitions"]],
            [method, reset, reset],
        )
        for old, draw, clear in [(False, method, reset), (True, direct, new_reset)]:
            self.assertEqual(r.obligations(old=old), {(draw, decl)})
            self.assert_calls(
                r, draw, [("crate.run", "reaches"), ("crate.print", "covered")], old=old
            )
            self.assert_calls(r, clear, [("crate.run", "reaches")] * 2, old=old)
            self.assert_calls(
                r, decl, [("crate.run", "reaches"), ("crate.print", "reaches")], old=old
            )
