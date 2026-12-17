from contextlib import contextmanager as managed, asynccontextmanager
from collections.abc import Iterator, AsyncGenerator
class Writer:
    def send(self): return 1
class Reader:
    def send(self): pass
@managed
def writer() -> Iterator[Writer]:
    yield Writer()
@asynccontextmanager
async def reader() -> AsyncGenerator[Reader, None]:
    yield Reader()
def upload():
    with writer() as dst: dst.send()
async def download():
    async with reader() as src: src.send()
