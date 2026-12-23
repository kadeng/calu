"""Compare Python call sites to PyO3 declarations without compiling an extension.

Each pair runs with an overlay, a disk update, two cold views and a restart.
Most fixtures deliberately omit the runtime registration; those of the two tests
with `pymodule` in their name have a `#[pymodule]`. The names give candidates only,
even when there is exactly one definition with this spelling.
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
        r = self.compare_scenario(
            "cross-language/pyo3_class_and_constructor", [MODEL, CTOR], outline=["lib.rs"]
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
        r = self.compare_scenario("cross-language/pyo3_operations", [get, put, load])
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
        ctor = "crate.methods.LocalModel.create"
        cls = "crate.model.PyModel"
        r = self.compare_scenario(
            "cross-language/pyo3_cross_file_pyclass_and_pymethods",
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
        call_id = "crate.PyScorer.__call__"
        ctor_id = "crate.PyScorer.create"
        r = self.compare_scenario(
            "cross-language/pyo3_pyo3_call_operation_and_hydra_target", [call_id, ctor_id]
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
        r = self.compare_scenario(
            "cross-language/pyo3_prelude_qualified_pyo3_attributes",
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
        r = self.compare_scenario(
            "cross-language/pyo3_pymodule_and_field_accessors",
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
        r = self.compare_scenario(
            "cross-language/pyo3_indirect_ctor_typed_call_and_pymodule_export_alias",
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

    def test_a_site_in_another_language_says_whether_a_binding_is_modelled(self):
        """A site in another language than its target is `foreign`, and `bound` with PyO3.

        The scenario `cross-language/foreign_sites` has a Python method `Store.is_empty`
        and the Rust methods `Bin.drain` and `Pipe.flush`. A Rust and a TypeScript
        function call a member of the same name as the Python method. Python functions
        call `drain` and `flush`. The two states differ in the PyO3 attributes of `Bin`:
        after the edit the class is exported to Python. `Pipe` is exported in neither.
        No answer changes with the flags: every site here that is not resolved stays
        `unknown`.
        """
        is_empty, drain, flush = "store.Store.is_empty", "crate.Bin.drain", "crate.Pipe.flush"
        r = self.compare_scenario("cross-language/foreign_sites", [is_empty, drain, flush])

        def flags(target, old):
            """Give the answer and the two flags of each site of a target.

            Args:
                target: The target.
                old: True for the state before the edit.

            Returns:
                Owner -> (answer, `foreign`, `bound`); the flags are None where the
                site's row does not have them.
            """
            return {
                s["owner"]: (s["answer"], s.get("foreign"), s.get("bound"))
                for s in r.sites(target, old=old)
            }

        for old in (True, False):
            # Python sites of a Python target carry no flag. The Rust and the TypeScript
            # site are there for the name alone: nothing binds a Python method to them.
            self.assertEqual(
                flags(is_empty, old),
                {
                    "client.none_kept": ("reaches", None, None),
                    "client.check": ("unknown", None, None),
                    "crate.none_left": ("unknown", True, False),
                    "list.blank": ("unknown", True, False),
                },
            )
            # `Pipe` is an ordinary Rust struct in both states: nothing binds Python to
            # it, and the Python site is there for the name alone.
            self.assertEqual(flags(flush, old), {"client.flush_any": ("unknown", True, False)})
            # After the edit `Bin` is exported with PyO3, and the Python sites rest on
            # that. A query over two views takes a unit's Python names from both, as it
            # does to find callers across a rename, so the sites of the state before
            # the edit are bound as well. The TypeScript site is bound in neither.
            self.assertEqual(
                flags(drain, old),
                {
                    "client.empty_the_bin": ("unknown", True, True),
                    "client.empty_any": ("unknown", True, True),
                    "list.drainAll": ("unknown", True, False),
                },
            )

    def test_items_inside_a_method_are_not_exported(self):
        """A trait or impl in the body of a #[pymethods] method is ordinary Rust."""
        r = self.compare_scenario(
            "cross-language/pyo3_items_inside_a_method",
            ["crate.Job.start.Step.rewind", "crate.Job.stop"],
            outline=["lib.rs"],
        )
        self.assertEqual(
            r.outlines["lib.rs"]["python_exports"],
            {
                "Job": {"library": "PyO3", "name": "Job", "operation": "class"},
                "Job.start": {"library": "PyO3", "name": "start", "operation": "callable"},
                "Job.stop": {"library": "PyO3", "name": "stop", "operation": "callable"},
            },
        )
        for old in (True, False):
            for site in r.sites("crate.Job.start.Step.rewind", old=old, path="client.py"):
                self.assertFalse(site["bound"], site)
            self.assert_calls(r, "crate.Job.stop", [("client.run", "unknown")], old=old)

    def test_tuple_field_accessors(self):
        """Export tuple fields under their explicit names, and keep Rust reads by index."""
        r = self.compare_scenario(
            "cross-language/pyo3_tuple_field_accessors",
            ["crate.Pair.0", "crate.Pair.1", "crate.Pair.1#2"],
            outline=["lib.rs"],
        )
        self.assertEqual(
            r.outlines["lib.rs"]["python_exports"],
            {
                "Pair": {"library": "PyO3", "name": "Pair", "operation": "class"},
                "Pair.0": {"library": "PyO3", "name": "first", "operation": "getter"},
                "Pair.1": {"library": "PyO3", "name": "second", "operation": "getter"},
                "Pair.1#2": {"library": "PyO3", "name": "second", "operation": "setter"},
            },
        )
        self.assertEqual(
            [(s["owner"], s["kind"], s["answer"]) for s in r.sites("crate.Pair.0")],
            [("client.read", "read", "unknown"), ("crate.sum", "read", "reaches")],
        )
        self.assertEqual(r.sites("crate.Pair.1"), [])
        self.assertEqual(
            [(s["owner"], s["kind"], s["answer"]) for s in r.sites("crate.Pair.1#2")],
            [("client.write", "write", "unknown")],
        )

    def test_explicit_name_of_a_property_keeps_its_prefix(self):
        """Strip get_ and set_ from a Rust method name, never from a #[pyo3(name)]."""
        point = "crate.Point."
        r = self.compare_scenario(
            "cross-language/pyo3_renamed_property_methods",
            [point + m for m in ("sum", "put_sum", "get_total", "set_total")],
            outline=["lib.rs"],
        )
        exports = r.outlines["lib.rs"]["python_exports"]
        self.assertEqual(
            {k: (v["name"], v["operation"]) for k, v in exports.items()},
            {
                "Point": ("Point", "class"),
                "Point.sum": ("get_total", "getter"),
                "Point.put_sum": ("set_total", "setter"),
                "Point.get_total": ("total", "getter"),
                "Point.set_total": ("total", "setter"),
            },
        )
        for method, owner in [
            ("sum", "client.read_renamed"),
            ("put_sum", "client.write_renamed"),
            ("get_total", "client.read_plain"),
            ("set_total", "client.write_plain"),
        ]:
            self.assertEqual(
                [(s["owner"], s["answer"]) for s in r.sites(point + method)],
                [(owner, "unknown")],
            )

    def test_rename_all_applies_to_generated_accessors(self):
        """rename_all renames the fields without a name of their own."""
        r = self.compare_scenario(
            "cross-language/pyo3_rename_all_fields",
            ["crate.Point.foo_bar", "crate.Point.other_field", "crate.Limits.max_size#2"],
            outline=["lib.rs"],
        )
        exports = r.outlines["lib.rs"]["python_exports"]
        self.assertEqual(
            {k: v["name"] for k, v in exports.items()},
            {
                "Point": "Point",
                "Point.foo_bar": "fooBar",
                "Point.other_field": "kept_name",
                "Limits": "Limits",
                "Limits.max_size": "MAX_SIZE",
                "Limits.max_size#2": "MAX_SIZE",
            },
        )
        for target, owner in [
            ("crate.Point.foo_bar", "client.renamed"),
            ("crate.Point.other_field", "client.explicit"),
            ("crate.Limits.max_size#2", "client.limit"),
        ]:
            self.assertEqual(
                [(s["owner"], s["answer"]) for s in r.sites(target)], [(owner, "unknown")]
            )

    def test_each_rename_all_rule(self):
        """Apply every rule of PyO3, and disclose a rule or name that is not modelled."""
        template = """#[pyclass(get_all, rename_all = "RULE")]
struct Point { FIELD: i32 }
"""
        rules = {
            "camelCase": "fooBar2",
            "kebab-case": "foo-bar2",
            "lowercase": "foo_bar2",
            "PascalCase": "FooBar2",
            "SCREAMING-KEBAB-CASE": "FOO-BAR2",
            "SCREAMING_SNAKE_CASE": "FOO_BAR2",
            "snake_case": "foo_bar2",
            "UPPERCASE": "FOO_BAR2",
        }
        cases = [(rule, "foo_bar2", name, None) for rule, name in rules.items()] + [
            ("Train-Case", "foo_bar2", "foo_bar2", "Point.foo_bar2 (rename_all) at line 2"),
            ("snake_case", "fooBar", "fooBar", "Point.fooBar (rename_all) at line 2"),
            ("UPPERCASE", "fooBar", "FOOBAR", None),
        ]
        for rule, field, name, gap in cases:
            with self.subTest(rule=rule, field=field):
                src = template.replace("RULE", rule).replace("FIELD", field)
                r = self.compare(
                    {"lib.rs": src},
                    {"lib.rs": src.replace("i32", "i64")},
                    ["crate.Point." + field],
                    gaps={"lib.rs": gap} if gap else (),
                    outline=["lib.rs"],
                )
                exports = r.outlines["lib.rs"]["python_exports"]
                self.assertEqual(exports["Point." + field]["name"], name)

    def test_a_class_name_outside_ascii(self):
        """A letter outside ASCII beside or inside a class name is a part of the identifier."""
        target = "crate.Öl.new"
        r = self.compare_scenario("cross-language/pyo3_non_ascii_class_name", [target])
        self.assertEqual(
            [(s["owner"], s["kind"], s["answer"]) for s in r.sites(target, path="app.py")],
            [("app.the_class", "construct", "unknown")],
        )
