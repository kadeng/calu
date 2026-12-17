class Op:
    def __call__(self, x: int) -> int: return x
def wrap(f): return f
@wrap
def make_op() -> Op: return Op()
class Factory:
    @wrap
    def make_op(self) -> Op: return Op()
def run_ops(fac: Factory):
    op = make_op()
    op(1)
    fac.make_op()(2)
