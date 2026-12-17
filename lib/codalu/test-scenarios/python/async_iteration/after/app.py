from collections.abc import Iterator, AsyncIterator
class A:
    def show(self): return 1
class B:
    def show(self): return 1
class Rows:
    def __iter__(self) -> Iterator[A]: yield A()
    async def __aiter__(self) -> AsyncIterator[B]: yield B()
def plain(rows: Rows):
    for item in rows: item.show()
async def task(rows: Rows):
    async for item in rows: item.show()
