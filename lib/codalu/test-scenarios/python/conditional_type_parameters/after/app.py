from shapes import Circle as Round, Square

FLAG = True

if FLAG:

    def show[T: Round](x: T) -> None:
        x.draw()

    class Frame[T: Round]:
        def __init__(self, item: T) -> None:
            self.item = item

        def show(self, x: T) -> None:
            x.draw()

    def redirected[T: Square](x: T) -> None:
        x.draw()

else:

    def show[T: Square](x: T) -> None:
        x.draw()

    class Frame[T: Square]:
        def __init__(self, item: T) -> None:
            self.item = item

        def show(self, x: T) -> None:
            x.draw()

    def redirected[T: Round](x: T) -> None:
        x.draw()
