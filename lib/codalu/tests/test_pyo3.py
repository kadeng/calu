"""Compare Python call sites to PyO3 declarations without compiling an extension.

Each pair runs with an overlay, a disk update, two cold views and a restart.
The fixtures deliberately omit runtime registration. The names give candidates
only, even when there is exactly one definition with this spelling.
"""

from scenario import Scenario

CLASS = """#[pyo3::pymethods]
impl PyModel {
    #[new]
    fn create() -> Self { PyModel }
    #[getter]
    fn get_cost(&self) -> u32 { 1 }
    #[setter(cost)]
    fn update_cost(&mut self, value: u32) {}
    #[classmethod]
    #[pyo3(name = "load")]
    fn from_bytes() -> Self { PyModel }
}
#[pyclass(unsendable, name = "Model", module = "native")]
struct PyModel;
"""
MODEL = "crate.PyModel"
CTOR = MODEL + ".create"


class PythonBindings(Scenario):
    """Require spelling evidence in the right language for each native export."""

    def test_class_and_constructor(self):
        """Find calls through an import alias and a dynamic module on both sides of a rename."""
        caller = """from native import Model as Train
def fit(): return Train()
def load(lib): return lib.Model.load()
def build(lib): return lib.Model()
def after(lib): return lib.Network()
def assign(lib): return lib.Model
def unrelated(lib): return lib.create()
"""
        r = self.compare(
            {"lib.rs": CLASS, "client.py": caller, "helper.rs": "fn run() { Model(); }"},
            {"lib.rs": CLASS.replace('"Model"', '"Network"')},
            [MODEL, CTOR],
            outline=["lib.rs"],
        )
        self.assertIn(CTOR, r.diff["candidates"])
        self.assertIn(MODEL, r.diff["candidates"])
        self.assertEqual(
            r.outlines["lib.rs"]["python_exports"]["PyModel.create"],
            {"library": "PyO3", "operation": "constructor", "name": "Network"},
        )
        for target in [MODEL, CTOR]:
            for old in [True, False]:
                hits = r.sites(target, old=old, kind="construct", path="client.py")
                self.assertEqual(
                    {h["owner"] for h in hits}, {"client.fit", "client.build", "client.after"}
                )
                for hit in hits:
                    self.assertEqual(hit["answer"], "unknown")
                    self.assertIn("PyO3", hit["reason"])
            self.assertFalse(r.sites(target, path="helper.rs"))
            self.assertFalse(r.sites(target, owner="client.unrelated"))
        self.assertTrue(r.sites(MODEL, owner="client.assign", answer="unknown"))
        self.assertTrue(r.sites(MODEL, owner="client.load", answer="unknown"))
        self.assertFalse(r.sites(CTOR, owner="client.assign"))
        self.assertFalse(r.sites(CTOR, owner="client.load"))

    def test_operations(self):
        """Separate reads, writes, associated functions and calls through a property value."""
        get = MODEL + ".get_cost"
        put = MODEL + ".update_cost"
        load = MODEL + ".from_bytes"
        r = self.compare(
            {
                "lib.rs": CLASS,
                "client.py": """def examine(model):
    a = model.cost
    model.cost = 2
    return model.load()
def other(model): return model.get_cost()
""",
            },
            {"lib.rs": CLASS.replace("{ 1 }", "{ 2 }")},
            [get, put, load],
        )
        for target, kind, line in [(get, "read", 2), (put, "write", 3), (load, "call", 4)]:
            hits = r.sites(target, path="client.py")
            self.assertEqual(
                [(h["kind"], h["line"], h["answer"]) for h in hits], [(kind, line, "unknown")]
            )

    def test_renamed_function_and_alias_chain(self):
        """Retain a public name, a re-export alias and a callback after removing the attribute."""
        src = """#[pyo3::pyfunction(signature = (arg, *, other = None), name = "save")]
fn save_impl() {}
#[pyfunction]
fn reset() {}
"""
        r = self.compare(
            {
                "lib.rs": src,
                "native.pyi": "def save(): ...\n",
                "facade.py": "from native import save as store\n",
                "client.py": """from facade import store as publish
def run(): return publish()
def callback(lib): return map(lib.save, [])
def dynamic(lib): return getattr(lib, "save")
def direct(lib): return lib.reset()
def shadow(): return save()
def save(): return 0
""",
            },
            {"lib.rs": src.split("\n", 1)[1]},
            ["crate.save_impl", "crate.reset"],
        )
        for old in [True, False]:
            for owner in ["client.run", "client.callback", "client.dynamic"]:
                self.assertTrue(
                    r.sites("crate.save_impl", owner=owner, answer="unknown", old=old), r.impact
                )
            self.assertTrue(
                r.sites("crate.save_impl", owner="client.shadow", answer="ruled_out", old=old)
            )
            self.assertTrue(
                r.sites("crate.reset", owner="client.direct", answer="unknown", old=old)
            )
        self.assertIn("crate.save_impl", r.diff["candidates"])

    def test_no_macro_inference(self):
        """Do not give another library's attributes or an ordinary impl PyO3 semantics."""
        src = """#[other::pyclass(name = "Model")]
struct PyModel;
impl PyModel {
    #[new]
    fn create() -> Self { PyModel }
}
"""
        r = self.compare(
            {"lib.rs": src, "client.py": "m = native.Model()\n"},
            {"lib.rs": src.replace("Self", "PyModel")},
            [MODEL, CTOR],
            outline=["lib.rs"],
        )
        self.assertEqual(r.outlines["lib.rs"]["python_exports"], {})
        for target in [MODEL, CTOR]:
            self.assertFalse(r.sites(target, path="client.py"))

    def test_cross_file_pyclass_and_pymethods(self):
        """Resolve a renamed #[pyclass] across Rust files for #[pymethods] #[new] constructors."""
        model = '#[pyclass(name = "Model", module = "native")]\npub struct PyModel;\n'
        methods = """use crate::model::PyModel as LocalModel;
#[pyo3::pymethods]
impl LocalModel {
    #[new]
    fn create() -> Self { LocalModel }
}
"""
        caller = """from native import Model as Train
def fit(): return Train()
def build(lib): return lib.Model()
def after(lib): return lib.Network()
"""
        ctor = "crate.methods.LocalModel.create"
        cls = "crate.model.PyModel"
        r = self.compare(
            {
                "lib.rs": "mod model;\nmod methods;\n",
                "model.rs": model,
                "methods.rs": methods,
                "client.py": caller,
            },
            {"model.rs": model.replace('"Model"', '"Network"')},
            [cls, ctor],
            outline=["methods.rs"],
        )
        self.assertIn(cls, r.diff["candidates"])
        self.assertIn(ctor, r.diff["candidates"])
        self.assertEqual(
            r.outlines["methods.rs"]["python_exports"]["LocalModel.create"],
            {"library": "PyO3", "operation": "constructor", "name": "Network"},
        )
        for old in (True, False):
            hits = r.sites(ctor, old=old, kind="construct", path="client.py")
            self.assertEqual(
                {h["owner"] for h in hits}, {"client.fit", "client.build", "client.after"}
            )

    def test_pyo3_call_operation_and_hydra_target(self):
        """PyO3 __call__ finds Python class selectors and Hydra YAML _target_ entries."""
        rust = """#[pyclass(name = "Scorer", module = "native")]
pub struct PyScorer;
#[pyo3::pymethods]
impl PyScorer {
    #[new]
    fn create() -> Self { PyScorer }
    fn __call__(&self, text: &str) -> u32 { 1 }
}
"""
        caller = """from native import Scorer as S
def make(): return S()
def direct(lib): return lib.Scorer()
def explicit(obj): return obj.__call__("x")
def renamed(lib): return lib.Ranker()
def unrelated(fn): return fn("x")
"""
        config = """trainer:
  _target_: native.Scorer
  lr: 0.01
ignored:
  name: Scorer
"""
        call_id = "crate.PyScorer.__call__"
        ctor_id = "crate.PyScorer.create"
        r = self.compare(
            {"lib.rs": rust, "client.py": caller, "conf.yaml": config},
            {"lib.rs": rust.replace('"Scorer"', '"Ranker"')},
            [call_id, ctor_id],
        )
        self.assertIn(call_id, r.diff["candidates"])
        for old in (True, False):
            py_hits = r.sites(call_id, old=old, path="client.py")
            self.assertEqual(
                {h["owner"] for h in py_hits},
                {"client", "client.make", "client.direct", "client.explicit", "client.renamed"},
            )
            self.assertFalse(r.sites(call_id, old=old, owner="client.unrelated"))
        for target in (call_id, ctor_id):
            yaml_hits = r.sites(target, old=True, path="conf.yaml", kind="name_in_text")
            self.assertEqual(len(yaml_hits), 1, (target, yaml_hits))
            self.assertEqual(yaml_hits[0]["key_path"], "trainer._target_")
            self.assertEqual(yaml_hits[0]["arguments"], ["lr"])
            self.assertEqual(yaml_hits[0]["answer"], "unknown")
