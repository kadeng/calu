try:
    from .fast import Mixin as Common
except ImportError:
    from .slow import Mixin as Common


class Client(Common):
    pass
