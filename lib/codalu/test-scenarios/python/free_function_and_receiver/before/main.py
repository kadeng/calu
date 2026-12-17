from typing import Any, Callable, Protocol
from contextlib import asynccontextmanager
from collections.abc import AsyncGenerator
class Running:
    def status(self): return 0
class Job(Protocol):
    def __call__(self): ...
@asynccontextmanager
async def running() -> AsyncGenerator[Running]: yield Running()
async def active():
    async with running() as run: return run.status()
def typed(run: Running): return run.status()
def callback(run: Callable): return run()
def uncertain(run: Any): return run
def either(run: Running | Any): return run
def protocol(run: Job): return run()
