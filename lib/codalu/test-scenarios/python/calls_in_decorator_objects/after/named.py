import plugins
from plugins import registry as shared

class Size:
    @property
    def width(self) -> int: return 1
    @width.setter
    def width(self, value: int) -> None: pass

@shared().register
def first(): pass
@plugins.registry().register
def second(): pass
@shared().register(1)
def third(): pass
