from typing import Annotated, Literal

import models
from models import Inner
from models import Inner as Renamed


class Bare:
    x: "Inner"


class Generic:
    x: "list[Inner]"


class Optional:
    x: "Inner | None" = None


class Dotted:
    x: "dict[str, models.Inner]"


class Aliased:
    x: "tuple[Renamed, ...]"


class Nested:
    x: "dict[str, 'list[Inner]']"


class Multiline:
    x: """
        list[
            Inner
        ]
    """


class Padded:
    x: " Inner "


class Values:
    x: Literal["Inner", "Inner-only"]
    y: Annotated[str, "not an Inner at all"]
    z: "Literal['Inner']"
