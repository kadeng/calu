class Foo:
    def get(self) -> int:
        return 2


class Annotated[T]:
    def get(self) -> T:
        raise ValueError
