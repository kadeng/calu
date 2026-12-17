from typing import Protocol
class Flushable(Protocol):
    @property
    def closed(self) -> bool: ...
    def flush(self) -> None: ...
class DiskLog:
    closed: bool = False
    def flush(self) -> None: pass
class MemLog:
    closed: bool = False
    def flush(self) -> None: pass
