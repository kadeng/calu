class Foo:
    def get(self) -> int:
        return 1


class Annotated[T]:
    def get(self) -> T:
        raise NotImplementedError
