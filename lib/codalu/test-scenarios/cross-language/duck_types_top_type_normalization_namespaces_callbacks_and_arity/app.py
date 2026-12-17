import storage
from typing import Any as Anything, Optional
from helper import GLOBAL_ANY, open_sink
class Box:
    def __init__(self, x: object) -> None:
        self.x = x
    def run(self, a: Optional[Anything], b: object) -> None:
        a.draw()
        y = b
        y.close()
        self.x.close()
        open_sink().flush()
        GLOBAL_ANY.flush()
        storage.get()
def check_attr(h):
    h.mode
    h.free_only_func()
