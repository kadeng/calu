"""Exercise implicit calls in temporary Python projects without importing them.

The framework tests use a small stub so no PyTorch installation is needed. It is
the file ``torch/nn/__init__.pyi`` in their scenario directories.
"""

from scenario import Scenario

MODULE = """class Module:
    def forward(self, x):
        '''Compute the result for the input.'''
    def __call__(self, x): ...
    def register_forward_hook(self, callback): ...
"""


class ProtocolSyntax(Scenario):
    """Compare both versions through the standalone worker in each indexing mode."""

    def test_conventions(self):
        """Iteration, copying, arithmetic and text conversion get one obligation each."""
        methods = "iter next len copy deepcopy contains hash getitem str add".split()
        targets = {f"app.Rows.__{name}__": f"convention.__{name}__" for name in methods}
        custom = "app.Rows.__custom__"
        result = self.compare_scenario("python/conventions", [*targets, custom])
        self.assertEqual(result.obligations(), set(targets.items()))
        for target in targets:
            self.assertEqual(result.sites(target), [])
        self.assert_calls(result, custom, [("app.consume", "reaches")])

    def test_attribute_hooks(self):
        """Reads, method calls, writes and deletes dispatch on their own receiver."""
        names = [
            "app.Record.__" + m + "__" for m in ("getattribute", "getattr", "setattr", "delattr")
        ]
        r = self.compare_scenario("python/attribute_hooks", names)
        for target, owners in zip(
            names,
            ["read invoke lookup", "read invoke lookup", "write dynamic", "remove delete"],
            strict=True,
        ):
            self.assertEqual(
                {s["owner"] for s in r.sites(target, answer="reaches")},
                {"app." + o for o in owners.split()},
            )
        self.assertEqual(r.obligations(), set())

    def test_copy_and_iteration(self):
        """Track member uses of clones and loop variables separately from their conventions."""
        target = "app.Row.run"
        r = self.compare_scenario("python/copy_and_iteration", [target])
        self.assert_calls(
            r, target, [("app." + n, "reaches") for n in ["by_clone", "deep", "loop", "explicit"]]
        )

    def test_call_forwarding(self):
        """Find the value call and the explicit forwarding site in different units."""
        source = """class Result:
    def display(self): return 1
class Render:
    def __call__(self, n) -> Result: return self.forward(n)
    def forward(self, n) -> Result: return Result()
def run(r: Render): return r(1).display()
"""
        call, forward, display = "app.Render.__call__", "app.Render.forward", "app.Result.display"
        result = self.compare(
            {"app.py": source},
            {"app.py": source.replace("self.forward(n)", "self.forward(n+1)")},
            [call, forward, display],
        )
        self.assertEqual(result.answers(call, expression="r"), {"app.run": "reaches"})
        self.assert_calls(result, forward, [("app.Render.__call__", "reaches")])
        self.assert_calls(result, display, [("app.run", "reaches")])

    def test_no_implicit_forward_for_ordinary_classes(self):
        """A method named forward does not give an unrelated class PyTorch semantics."""
        source = """class Pipeline:
    def __call__(self, x): return x
    def forward(self, x): return x + 1
def transform(p: Pipeline): return p(0)
def request(p: Pipeline): return p.forward(0)
"""
        target = "app.Pipeline.forward"
        result = self.compare(
            {"app.py": source}, {"app.py": source.replace("+ 1", "+ 2")}, [target]
        )
        self.assert_calls(result, target, [("app.request", "reaches")])

    def test_forward_hooks(self):
        """Find callback selection without guessing which calls have a live hook."""
        callback, target = "app.log_output", "app.Model.forward"
        result = self.compare_scenario("python/forward_hooks", [callback, target])
        self.assertEqual(result.answers(callback), {"app.install": "reaches"})
        self.assertEqual(result.answers(target, expression="net"), {"app.evaluate": "reaches"})
        self.assertEqual(
            result.answers(target, expression="net.forward"), {"app.direct": "reaches"}
        )

    def test_model_overrides_call(self):
        """A custom __call__ may bypass Module.__call__ and skip forward entirely."""
        target = "app.Model.forward"
        result = self.compare_scenario("python/model_overrides_call", [target])
        self.assertEqual(result.answers(target, expression="net"), {"app.evaluate": "unknown"})
