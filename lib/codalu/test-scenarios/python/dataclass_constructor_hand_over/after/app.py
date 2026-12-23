from dataclasses import dataclass

import sinks
from sinks import Masking, Middle, Named, Open, Plain, Record as Parent


class Super(Parent):
    def __init__(self) -> None:
        super().__init__(sinks.ToName(), sinks.BySuper())


class Keyword(Parent):
    def __init__(self) -> None:
        super().__init__("keyword", sink=sinks.ByKeyword())


class Explicit(Parent):
    def __init__(self) -> None:
        Parent.__init__(self, sinks.ToName(), sinks.ByClassName())


class Inherited(Middle):
    def __init__(self) -> None:
        super().__init__("inherited", sinks.ByInherited())


class NamedOnly(Named):
    def __init__(self) -> None:
        super().__init__(sink=sinks.KeywordOnly())


@dataclass
class Hooked(Parent):
    def __post_init__(self) -> None:
        super().__init__("hooked", sinks.ByPostInit())


class Masked(Masking):
    def __init__(self) -> None:
        super().__init__(sinks.ToMasking())


class MaskedByName(Masking):
    def __init__(self) -> None:
        Masking.__init__(self, sinks.ToMaskingByName())


class WithoutInit(Plain):
    def __init__(self) -> None:
        super().__init__(sinks.PastPlain())


class Undecided(Open):
    def __init__(self) -> None:
        super().__init__(sinks.Uncertain())


def construct() -> None:
    Middle(sinks.ToName(), sinks.ByConstruction())
    Masking(sinks.ToMaskingObject())
