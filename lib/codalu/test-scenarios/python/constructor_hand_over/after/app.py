from sinks import (
    Allocated,
    Base as Parent,
    ByClassName,
    ByInheritedInit,
    ByKeyword,
    ByNamedSuper,
    ByNew,
    BySibling,
    BySuper,
    Masking,
    Middle,
    Sibling,
    ToMasking,
    ToObject,
    Unrelated,
)


class Quiet(Middle):
    def __init__(self) -> None:
        super().__init__(BySuper())


class Named(Parent):
    def __init__(self) -> None:
        super(Named, self).__init__(ByNamedSuper(), "named")


class Keyword(Parent):
    def __init__(self) -> None:
        super().__init__(name="keyword", sink=ByKeyword())


class Explicit(Parent):
    def __init__(self) -> None:
        Parent.__init__(self, ByClassName())


class ExplicitMiddle(Middle):
    def __init__(self) -> None:
        Middle.__init__(self, ByInheritedInit())


class Pooled(Allocated):
    def __new__(cls) -> "Pooled":
        return super().__new__(cls, ByNew())


class Other(Unrelated):
    def __init__(self) -> None:
        super().__init__(ToObject())


class Masked(Masking):
    def __init__(self) -> None:
        super().__init__(ToMasking())


class Cooperative(Unrelated):
    def __init__(self) -> None:
        super().__init__(BySibling())


class Joined(Cooperative, Sibling):
    pass
