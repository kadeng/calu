"""Exercise implicit calls in temporary Python projects without importing them.

The framework tests use a small stub so no PyTorch installation is needed.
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
        source = """import copy
class Rows:
    def __iter__(self): return self
    def __next__(self): raise StopIteration
    def __len__(self): return 4
    def __copy__(self): return Rows()
    def __deepcopy__(self, memo): return Rows()
    def __contains__(self, value): return False
    def __hash__(self): return 1
    def __getitem__(self, i): return i
    def __str__(self): return "rows"
    def __add__(self, other): return self
    def __custom__(self): return self
def consume(rows: Rows):
    for row in rows: print(row)
    return (iter(rows), next(rows), len(rows), copy.copy(rows), copy.deepcopy(rows),
            1 in rows, hash(rows), rows[1], str(rows), rows + rows, rows.__custom__())
"""
        methods = "iter next len copy deepcopy contains hash getitem str add".split()
        targets = {f"app.Rows.__{name}__": f"convention.__{name}__" for name in methods}
        custom = "app.Rows.__custom__"
        result = self.compare(
            {"app.py": source},
            {"app.py": source.replace("return 4", "return 3")},
            [*targets, custom],
        )
        self.assertEqual(result.obligations(), set(targets.items()))
        for target in targets:
            self.assertEqual(result.sites(target), [])
        self.assert_calls(result, custom, [("app.consume", "reaches")])

    def test_attribute_hooks(self):
        """Reads, method calls, writes and deletes dispatch on their own receiver."""
        source = """class Record:
    def __getattribute__(self, name): return super().__getattribute__(name)
    def __getattr__(self, name): return None
    def __setattr__(self, name, value): pass
    def __delattr__(self, name): pass
def read(x: Record): return x.label
def invoke(x: Record): return x.fetch()
def write(x: Record): x.label = 1
def remove(x: Record): del x.label
def lookup(x: Record): return getattr(x, "label")
def dynamic(x: Record): setattr(x, "label", 1)
def delete(x: Record): delattr(x, "label")
"""
        names = [
            "app.Record.__" + m + "__" for m in ("getattribute", "getattr", "setattr", "delattr")
        ]
        r = self.compare(
            {"app.py": source}, {"app.py": source.replace("return None", "return 0")}, names
        )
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
        source = """from copy import copy as clone, deepcopy
from typing import Iterator
class Row:
    def run(self): return 1
class JobList:
    def __iter__(self) -> Iterator[Row]: return iter([])
def by_clone(row:Row): return clone(row).run()
def deep(row:Row): return deepcopy(row).run()
def loop(jobs:JobList):
    for row in jobs: row.run()
def explicit(jobs:JobList):
    for row in iter(jobs): row.run()
"""
        target = "app.Row.run"
        r = self.compare(
            {"app.py": source}, {"app.py": source.replace("return 1", "return 2")}, [target]
        )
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
        source = """from torch.nn import Module
class Model(Module):
    def forward(self, x): return x
def log_output(module, args, output): return output
def install(net: Model): return net.register_forward_hook(log_output)
def remove(handle): handle.remove()
def evaluate(net: Model, x): return net(x)
def direct(net: Model, x): return net.forward(x)
"""
        callback, target = "app.log_output", "app.Model.forward"
        result = self.compare(
            {"app.py": source, "torch/nn/__init__.pyi": MODULE},
            {"app.py": source.replace("return output", "return output + 1")},
            [callback, target],
        )
        self.assertEqual(result.answers(callback), {"app.install": "reaches"})
        self.assertEqual(result.answers(target, expression="net"), {"app.evaluate": "reaches"})
        self.assertEqual(
            result.answers(target, expression="net.forward"), {"app.direct": "reaches"}
        )

    def test_model_overrides_call(self):
        """A custom __call__ may bypass Module.__call__ and skip forward entirely."""
        source = """from torch.nn import Module
class Model(Module):
    def __call__(self,x): return 42
    def forward(self, x): return x
def evaluate(net: Model, x): return net(x)
"""
        target = "app.Model.forward"
        result = self.compare(
            {"app.py": source, "torch/nn/__init__.pyi": MODULE},
            {"app.py": source.replace("return x", "return x + 1")},
            [target],
        )
        self.assertEqual(result.answers(target, expression="net"), {"app.evaluate": "unknown"})
