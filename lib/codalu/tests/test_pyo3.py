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

    def test_prelude_qualified_pyo3_attributes(self):
        """Accept pyo3::prelude::* attributes identically to bare or two-segment forms."""
        src = """#[pyo3::prelude::pyclass(name = "Model", module = "native")]
pub struct PyModel;
#[pyo3::prelude::pymethods]
impl PyModel {
    #[pyo3::prelude::new]
    fn create() -> Self { PyModel }
    #[pyo3::prelude::getter]
    fn get_cost(&self) -> u32 { 1 }
}
#[pyo3::prelude::pyfunction(name = "predict")]
fn predict_impl() -> u32 { 2 }
"""
        caller = """from native import Model as Train, predict
def fit(): return Train()
def read(m): return m.cost
def run(): return predict()
"""
        r = self.compare(
            {"lib.rs": src, "client.py": caller},
            {"lib.rs": src.replace("{ 1 }", "{ 3 }")},
            [
                "crate.PyModel",
                "crate.PyModel.create",
                "crate.PyModel.get_cost",
                "crate.predict_impl",
            ],
            outline=["lib.rs"],
        )
        self.assertEqual(
            r.outlines["lib.rs"]["python_exports"],
            {
                "PyModel": {"library": "PyO3", "name": "Model", "operation": "class"},
                "PyModel.create": {"library": "PyO3", "name": "Model", "operation": "constructor"},
                "PyModel.get_cost": {"library": "PyO3", "name": "cost", "operation": "getter"},
                "predict_impl": {"library": "PyO3", "name": "predict", "operation": "callable"},
            },
        )
        self.assert_calls(
            r, "crate.PyModel.create", [("client.fit", "unknown")], kinds=("construct",)
        )
        self.assert_calls(
            r, "crate.PyModel.get_cost", [("client.read", "unknown")], kinds=("read",)
        )
        self.assert_calls(r, "crate.predict_impl", [("client.run", "unknown")], kinds=("call",))

    def test_pymodule_and_field_accessors(self):
        """Export #[pymodule] modules/functions and get_all/set_all/get/set struct fields."""
        src = """#[pyclass(get_all, set_all, name = "Config")]
struct PyConfig {
    timeout: u32,
    #[pyo3(name = "max_retries")]
    retries: u32,
}
#[pyclass(name = "Opts")]
struct PyOpts {
    #[pyo3(get, set)]
    val: u32,
    #[pyo3(get)]
    ro: u32,
    internal: u32,
}
#[pymodule]
mod native {
    #[pyfunction]
    fn compute() -> u32 { 1 }
}
#[pymodule]
fn legacy_ext() {}
"""
        caller = """import native
import legacy_ext
def read_write(cfg, opts):
    a = cfg.timeout
    cfg.max_retries = 5
    b = opts.ro
    opts.val = 9
    opts.ro = 1
    return (a, b)
"""
        r = self.compare(
            {"lib.rs": src, "client.py": caller},
            {"lib.rs": src.replace("{ 1 }", "{ 2 }")},
            [
                "crate.native",
                "crate.legacy_ext",
                "crate.PyConfig.timeout",
                "crate.PyConfig.retries#2",
                "crate.PyOpts.val#2",
                "crate.PyOpts.ro",
            ],
            outline=["lib.rs"],
        )
        exports = r.outlines["lib.rs"]["python_exports"]
        self.assertEqual(
            exports["native"],
            {"library": "PyO3", "name": "native", "operation": "callable"},
        )
        self.assertEqual(
            exports["legacy_ext"],
            {"library": "PyO3", "name": "legacy_ext", "operation": "callable"},
        )
        self.assertEqual(
            exports["PyConfig.timeout"],
            {"library": "PyO3", "name": "timeout", "operation": "getter"},
        )
        self.assertEqual(
            exports["PyConfig.timeout#2"],
            {"library": "PyO3", "name": "timeout", "operation": "setter"},
        )
        self.assertEqual(
            exports["PyConfig.retries#2"],
            {"library": "PyO3", "name": "max_retries", "operation": "setter"},
        )
        self.assertNotIn("PyOpts.internal", exports)
        self.assert_calls(r, "crate.native", [("client", "unknown")], kinds=("import",))
        self.assert_calls(r, "crate.legacy_ext", [("client", "unknown")], kinds=("import",))
        self.assert_calls(
            r, "crate.PyConfig.timeout", [("client.read_write", "unknown")], kinds=("read",)
        )
        self.assert_calls(
            r, "crate.PyConfig.retries#2", [("client.read_write", "unknown")], kinds=("write",)
        )
        self.assert_calls(
            r, "crate.PyOpts.val#2", [("client.read_write", "unknown")], kinds=("write",)
        )
        self.assert_calls(r, "crate.PyOpts.ro", [("client.read_write", "unknown")], kinds=("read",))

    def test_pyo3_magic_methods_emit_convention_obligations(self):
        """Recognized dunder methods in #[pymethods] emit Python convention obligations."""
        src = """#[pyclass(name = "Buf")]
struct PyBuf;
#[pymethods]
impl PyBuf {
    fn __len__(&self) -> usize { 0 }
    fn __getitem__(&self, _idx: usize) -> u8 { 0 }
    fn __str__(&self) -> String { String::new() }
}
"""
        r = self.compare(
            {"lib.rs": src},
            {"lib.rs": src.replace("usize { 0 }", "usize { 1 }")},
            ["crate.PyBuf.__len__", "crate.PyBuf.__getitem__", "crate.PyBuf.__str__"],
        )
        obs = r.obligations()
        self.assertIn(("crate.PyBuf.__len__", "convention.__len__"), obs)
        self.assertIn(("crate.PyBuf.__getitem__", "convention.__getitem__"), obs)
        self.assertIn(("crate.PyBuf.__str__", "convention.__str__"), obs)

    def test_indirect_ctor_typed_call_and_pymodule_export_alias(self):
        """Track indirect PyO3 #[new] constructors, typed __call__, and #[pymodule_export]."""
        src = """#[pyclass(name = "Model", module = "native")]
pub struct PyModel;
#[pymethods]
impl PyModel {
    #[new]
    fn create() -> Self { PyModel }
    #[pyo3(name = "__call__")]
    fn invoke(&self, _x: &str) -> u32 { 1 }
}
fn helper() -> u32 { 2 }
#[pymodule]
mod ext {
    #[pymodule_export]
    use crate::helper as exported_helper;
}
"""
        caller = """from native import Model
from ext import exported_helper
def run_factory(fn): return fn()
def pass_model(): return run_factory(Model)
def local_alias(lib):
    cls = lib.Model
    return cls()
def typed_cls(cls: type[Model]): return cls()
def call_typed(m: Model): return m("x")
def use_exp(): return exported_helper()
"""
        r = self.compare(
            {"lib.rs": src, "client.py": caller},
            {"lib.rs": src.replace("{ 1 }", "{ 3 }")},
            ["crate.PyModel.create", "crate.PyModel.invoke", "crate.helper"],
        )
        self.assertEqual(
            {
                (s["owner"], s["kind"], s["answer"])
                for s in r.sites("crate.PyModel.create", path="client.py")
            },
            {
                ("client.pass_model", "select", "unknown"),
                ("client.local_alias", "construct", "unknown"),
                ("client.typed_cls", "construct", "unknown"),
            },
        )
        self.assertEqual(
            {
                (s["owner"], s["kind"], s["answer"])
                for s in r.sites("crate.PyModel.invoke", path="client.py")
            },
            {
                ("client", "import", "unknown"),
                ("client.pass_model", "reference", "unknown"),
                ("client.local_alias", "read", "unknown"),
                ("client.call_typed", "call", "unknown"),
            },
        )
        self.assertEqual(
            {
                (s["owner"], s["kind"], s["answer"])
                for s in r.sites("crate.helper", path="client.py")
            },
            {("client.use_exp", "call", "unknown")},
        )
