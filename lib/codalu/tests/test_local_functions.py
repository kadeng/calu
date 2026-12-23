"""A local function that is only ever called can't be reached from outside its parent.

Without this, a changed local function called ``kept`` sent every ``x.kept`` and every local
variable ``kept`` of the project to review. The answer outside is ``ruled_out`` only if nothing
inside the parent uses the name for more than a call. Each way in which the function can get out
is a case of its own here, because one that is missed would hide a caller.

The parent can be an anonymous function, such as the callback of a test. For those the projects
are the scenarios ``typescript/functions_in_callbacks`` and ``rust/functions_in_closures``.

The other tests write small projects to temporary directories. All start local codalu workers.
The fixture code never runs.
"""

import tempfile
import unittest
from pathlib import Path

# `scenario` puts the client below `python/` on the path, so it comes first.
# isort: off
from scenario import BINARY, SCENARIOS
from codalu import Worker
# isort: on

PYTHON_USER = "def user(x, kept):\n    x.kept()\n    return kept()\n"
TYPESCRIPT_USER = "export function user(x: any, kept: any) {\n  x.kept();\n  return kept();\n}\n"
RUST_USER = "pub fn user(take: fn(fn()), kept: fn()) {\n    kept();\n    take(kept);\n}\n"

PYTHON_STAYS = {
    "called": "def outer():\n    def kept(): pass\n    kept()\n",
    "called in a lambda": "def outer():\n    def kept(): pass\n    return lambda: kept()\n",
    "called in a nested function": (
        "def outer():\n    def kept(): pass\n    def other(): return kept()\n    return other\n"
    ),
    "calls itself": "def outer():\n    def kept(n): return n and kept(n - 1)\n    kept(3)\n",
    "its result is used": "def outer():\n    def kept(): return ''\n    return kept().strip()\n",
    "awaited": "async def outer():\n    async def kept(): pass\n    await kept()\n",
    "beside another function of inspect": (
        "import inspect\ndef outer(f):\n    def kept(): pass\n    kept()\n"
        "    return inspect.signature(f)\n"
    ),
    "in a method": "class C:\n    def m(self):\n        def kept(): pass\n        kept()\n",
}
PYTHON_GETS_OUT = {
    "returned": "def outer():\n    def kept(): pass\n    return kept\n",
    "returned by a lambda": "def outer():\n    def kept(): pass\n    return lambda: kept\n",
    "returns itself": "def outer():\n    def kept(): return kept\n    return kept()\n",
    "yielded": "def outer():\n    def kept(): pass\n    yield kept\n",
    "stored under its name": "def outer(o):\n    def kept(): pass\n    o.kept = kept\n",
    "stored under another name": "def outer():\n    def kept(): pass\n    g = kept\n    return g\n",
    "in a container": "def outer():\n    def kept(): pass\n    return {'kept': kept}\n",
    "in a comprehension": "def outer():\n    def kept(): pass\n    return [kept for _ in 'ab']\n",
    "passed on": "def outer(f):\n    def kept(): pass\n    f(kept=kept)\n",
    "passed on, unpacked": "def outer(f):\n    def kept(): pass\n    f(*[kept])\n",
    "a default": "def outer():\n    def kept(): pass\n    def g(k=kept): return k\n    return g\n",
    "in a class body": (
        "def outer():\n    def kept(s): pass\n    class K:\n        k = kept\n    return K\n"
    ),
    "assigned in a condition": "def outer():\n    def kept(): pass\n    if (g := kept): return g\n",
    "its attribute is read": "def outer():\n    def kept(): pass\n    return kept.__call__\n",
    "used as a decorator": (
        "def outer():\n    def kept(f): return f\n    @kept\n    def g(): pass\n    return g\n"
    ),
    "decorated": "def outer(register):\n    @register\n    def kept(): pass\n    kept()\n",
    "global": "def outer():\n    global kept\n    def kept(): pass\n    kept()\n",
    "nonlocal": (
        "def outer():\n    kept = None\n    def mid():\n        nonlocal kept\n"
        "        def kept(): pass\n        kept()\n    mid()\n    return kept\n"
    ),
    "locals()": "def outer():\n    def kept(): pass\n    kept()\n    return locals()\n",
    "an aliased eval": (
        "from builtins import eval as run\n\n\n"
        "def outer(text):\n    def kept(): pass\n    kept()\n    return run(text)\n"
    ),
    "sys._getframe()": (
        "import sys\ndef outer():\n    def kept(): pass\n    kept()\n    return sys._getframe()\n"
    ),
    "sys._current_frames()": (
        "import sys\ndef outer():\n    def kept(): pass\n    kept()\n"
        "    return sys._current_frames()\n"
    ),
    "inspect.trace()": (
        "import inspect\ndef outer():\n    def kept(): pass\n    kept()\n"
        "    return inspect.trace()\n"
    ),
    "inspect.getouterframes(), imported under another name": (
        "from inspect import getouterframes as callers\ndef outer(f):\n    def kept(): pass\n"
        "    kept()\n    return callers(f)\n"
    ),
    "inspect.getinnerframes(), of an aliased module": (
        "import inspect as i\ndef outer(tb):\n    def kept(): pass\n    kept()\n"
        "    return i.getinnerframes(tb)\n"
    ),
    "defined twice": (
        "def outer(a):\n    if a:\n        def kept(): pass\n"
        "    else:\n        def kept(): return 1\n    kept()\n"
    ),
}
TYPESCRIPT_STAYS = {
    "called": "function outer() {\n  function kept() {}\n  kept();\n}\n",
    "called in a closure": "function outer() {\n  function kept() {}\n  return () => kept();\n}\n",
    "its result is used": (
        "function outer() {\n  function kept() { return ''; }\n  return kept().length;\n}\n"
    ),
}
TYPESCRIPT_GETS_OUT = {
    "returned": "function outer() {\n  function kept() {}\n  return kept;\n}\n",
    "in an object by its name": "function outer() {\n  function kept() {}\n  return { kept };\n}\n",
    "stored": "function outer(o: any) {\n  function kept() {}\n  o.kept = kept;\n}\n",
    "passed on": "function outer(f: any) {\n  function kept() {}\n  f(kept);\n}\n",
    "spread": "function outer(f: any) {\n  function kept() {}\n  f(...[kept]);\n}\n",
    "bound": "function outer(o: any) {\n  function kept() {}\n  return kept.bind(o);\n}\n",
    "eval": (
        "function outer(text: string) {\n  function kept() {}\n  kept();\n  return eval(text);\n}\n"
    ),
}
RUST_STAYS = {
    "called": "pub fn outer() {\n    fn kept() {}\n    kept();\n}\n",
    "called in a closure": "pub fn outer() -> impl Fn() {\n    fn kept() {}\n    || kept()\n}\n",
}
RUST_GETS_OUT = {
    "returned": "pub fn outer() -> fn() {\n    fn kept() {}\n    kept\n}\n",
    "passed on": "pub fn outer(f: fn(fn())) {\n    fn kept() {}\n    f(kept);\n}\n",
    "in a struct by its name": "pub fn outer() -> X {\n    fn kept() {}\n    X { kept }\n}\n",
    "in a macro": "pub fn outer() {\n    fn kept() {}\n    register!(kept);\n}\n",
    "with an attribute macro": (
        "pub fn outer() {\n    #[register]\n    fn kept() {}\n    kept();\n}\n"
    ),
}


class LocalFunctions(unittest.TestCase):
    """Places outside the parent that use the same name."""

    def answers(self, worker, view, target, user):
        """Ask who may use a local function, and check the reply's `confined` entry for it.

        The entry has to name the parent if no place in `user` is `unknown`, and has to be
        absent otherwise.

        Args:
            worker: The running program.
            view: The view.
            target: The function's ID.
            user: The file outside.

        Returns:
            (line, answer) of the places in `user`, and the answers in the other files.
        """
        reply = worker.call("impact", view=view, targets=[target])
        sites = reply["sites"]
        outside = [(site["line"], site["answer"]) for site in sites if site["path"] == user]
        out = any(answer == "unknown" for _line, answer in outside)
        confined = None if out else target.rpartition(".")[0]
        self.assertEqual(reply["confined"].get(target), confined)
        return outside, [site["answer"] for site in sites if site["path"] != user]

    def check(self, files, path, user, cases, expected):
        """Check the two places of the user's file for each form of a project's file.

        If `expected` is `ruled_out`, the other files must have places too, all `reaches`.
        Each form gets its own temporary directory and worker.

        Args:
            files: The project's other files, the user's among them.
            path: The file that holds the local function.
            user: The user's file, which has the places on lines 2 and 3.
            cases: Name of the form -> text of `path`.
            expected: The answer for both places.
        """
        for name, text in cases.items():
            with (
                self.subTest(language=Path(path).suffix, form=name),
                tempfile.TemporaryDirectory() as folder,
                Worker(BINARY) as worker,
            ):
                for file, content in {**files, path: text}.items():
                    where = Path(folder, file)
                    where.parent.mkdir(parents=True, exist_ok=True)
                    where.write_text(content)
                view = worker.call("open", root=folder)["view"]
                outline = worker.call("outline", view=view, path=path)
                kept = next(u["name"] for u in outline["units"] if u["name"].endswith("kept"))
                target = f"{outline['module']}.{kept}"
                outside, inside = self.answers(worker, view, target, user)
                self.assertEqual(outside, [(2, expected), (3, expected)])
                if expected == "ruled_out":
                    self.assertEqual(set(inside), {"reaches"})

    def test_python(self):
        """Every form of a use in Python."""
        files = {"user.py": PYTHON_USER}
        self.check(files, "a.py", "user.py", PYTHON_STAYS, "ruled_out")
        self.check(files, "a.py", "user.py", PYTHON_GETS_OUT, "unknown")

    def test_typescript(self):
        """The forms that TypeScript writes in another way."""
        files = {"user.ts": TYPESCRIPT_USER}
        self.check(files, "a.ts", "user.ts", TYPESCRIPT_STAYS, "ruled_out")
        self.check(files, "a.ts", "user.ts", TYPESCRIPT_GETS_OUT, "unknown")

    def test_rust(self):
        """A nested `fn` item, with macros, which codalu doesn't expand."""
        files = {
            "Cargo.toml": "[package]\nname = 'x'\nversion = '0.1.0'\n",
            "src/lib.rs": "mod a;\nmod user;\n",
            "src/user.rs": RUST_USER,
        }
        self.check(files, "src/a.rs", "src/user.rs", RUST_STAYS, "ruled_out")
        self.check(files, "src/a.rs", "src/user.rs", RUST_GETS_OUT, "unknown")

    def in_scenario(self, name, path):
        """Ask who may use each local function of a file in a checked-in scenario.

        Args:
            name: The scenario.
            path: The file.

        Returns:
            Last name of the function -> (codalu's `confined` entry for it without the module,
            None if there is none; the answers in the file itself; those in other files). A
            list of answers has each one once.
        """
        found = {}
        with Worker(BINARY) as worker:
            view = worker.call("open", root=str(SCENARIOS / name))["view"]
            outline = worker.call("outline", view=view, path=path)
            for unit in outline["units"]:
                if unit["kind"] != "function" or "." not in unit["name"]:
                    continue
                target = f"{outline['module']}.{unit['name']}"
                reply = worker.call("impact", view=view, targets=[target])
                around = reply["confined"].get(target)
                here, elsewhere = (
                    {s["answer"] for s in reply["sites"] if (s["path"] == path) is inside}
                    for inside in (True, False)
                )
                found[unit["name"].rpartition(".")[2]] = (
                    around and around.removeprefix(f"{outline['module']}."),
                    sorted(here),
                    sorted(elsewhere),
                )
        return found

    def test_a_function_in_a_callback(self):
        """One that is only called there can't be reached from outside, in a block or not.

        Each name is also called in another file, as a method and as a parameter.
        """
        found = self.in_scenario("typescript/functions_in_callbacks", "store.test.ts")
        inside, outside = ["reaches"], ["ruled_out"]
        callbacks = {name: around for name, (around, _here, _elsewhere) in found.items()}
        test = callbacks["hoisted"]
        self.assertRegex(test, r"^<local@describe-[0-9a-f]{8}>\.<local@it-[0-9a-f]{8}>$")
        self.assertEqual(
            found,
            {
                "makeStore": (test.partition(".")[0], inside, outside),
                "inBlock": (test, inside, outside),
                "hoisted": (test, inside, outside),
                "returned": (None, inside, ["unknown"]),
                "passed": (None, inside, ["unknown"]),
                "stored": (None, inside, ["unknown"]),
            },
        )

    def test_a_function_declared_in_a_block_of_a_script(self):
        """Without strict mode it is there after the block, and at the top of a file for all."""
        found = self.in_scenario("typescript/functions_in_callbacks", "legacy.js")
        self.assertEqual(found["dump"], ("<local@setup>", ["reaches"], ["ruled_out"]))
        with Worker(BINARY) as worker:
            root = SCENARIOS / "typescript/functions_in_callbacks"
            view = worker.call("open", root=str(root))["view"]
            answers, _here = self.answers(worker, view, "legacy.trace", "user.ts")
            self.assertEqual(answers, [(17, "unknown"), (18, "unknown")])

    def test_a_function_in_a_closure_of_rust(self):
        """A `fn` two blocks deep in a closure stays there; one the closure returns gets out."""
        found = self.in_scenario("rust/functions_in_closures", "src/lib.rs")
        self.assertEqual(
            found,
            {
                "double": ("doubled.<local@closure>", ["reaches"], ["ruled_out"]),
                "handle": (None, ["reaches"], ["unknown"]),
            },
        )

    def test_a_method_of_a_local_class_is_not_a_local_function(self):
        """Its name is an attribute, so any object may carry it out."""
        text = "def outer():\n    class K:\n        def kept(self): pass\n    return K()\n"
        with tempfile.TemporaryDirectory() as folder, Worker(BINARY) as worker:
            Path(folder, "a.py").write_text(text)
            Path(folder, "user.py").write_text(PYTHON_USER)
            view = worker.call("open", root=folder)["view"]
            outside, _inside = self.answers(worker, view, "a.outer.K.kept", "user.py")
            self.assertIn((2, "unknown"), outside)

    def test_an_edit_that_lets_it_out_changes_the_answer(self):
        """The answer outside follows an overlay of the function's file.

        It is `unknown` when the overlay returns the function, and `ruled_out` when the overlay
        has the text on disk, where the function is only called.
        """
        stays, out = PYTHON_STAYS["called"], PYTHON_GETS_OUT["returned"]
        with tempfile.TemporaryDirectory() as folder, Worker(BINARY) as worker:
            Path(folder, "a.py").write_text(stays)
            Path(folder, "user.py").write_text(PYTHON_USER)
            view = worker.call("open", root=folder)["view"]
            for text, answer in ((out, "unknown"), (stays, "ruled_out")):
                edited = worker.call("view", base=view, files={"a.py": text})["view"]
                outside, _inside = self.answers(worker, edited, "a.outer.kept", "user.py")
                self.assertEqual(outside, [(2, answer), (3, answer)])

    def test_a_function_that_gets_out_in_one_view_is_not_confined(self):
        """A question over two views names it only if it stays inside in both."""
        with tempfile.TemporaryDirectory() as folder, Worker(BINARY) as worker:
            Path(folder, "a.py").write_text(PYTHON_STAYS["called"])
            view = worker.call("open", root=folder)["view"]
            out = worker.call("view", base=view, files={"a.py": PYTHON_GETS_OUT["returned"]})[
                "view"
            ]
            for old, new, confined in (
                (view, view, {"a.outer.kept": "a.outer"}),
                (view, out, {}),
                (out, view, {}),
            ):
                reply = worker.call("impact", old=old, new=new, targets=["a.outer.kept"])
                self.assertEqual(reply["confined"], confined)


if __name__ == "__main__":
    unittest.main()
