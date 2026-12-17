from typing import Protocol

class Runner(Protocol):
    @property
    def mode(self) -> str: ...
    def run(self) -> int: ...

class FakeRunner:
    def __init__(self) -> None:
        self.mode: str = "auto"
    def run(self) -> int:
        return 1

def start(r: Runner) -> int:
    return r.run()
