from factory import worker
def apply(kind: int | str): return worker(kind).run()
