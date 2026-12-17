from native import Model
from ext import exported_helper
def run_factory(fn): return fn()
def pass_model(): return run_factory(Model)
def local_alias(lib):
    cls = lib.Model
    return cls()
def typed_cls(cls: type[Model]): return cls()
def call_typed(m: Model): return m("x")
def use_exp(): return exported_helper()
