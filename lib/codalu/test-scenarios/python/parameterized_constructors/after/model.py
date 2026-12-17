from typing import Generic, Protocol, TypeVar
class Receiver(Protocol):
    def note(self, text: str) -> None: ...
class Listener:
    def note(self, text: str) -> None: pass
class Queue[T]:
    def __init__(self, listener: Receiver): self.sink = listener
    def put(self, value: T): self.sink.note(str(value))
T = TypeVar('T')
class Box(Generic[T]):
    def __init__(self, value: T): self.value = value
    def put(self, value: T): self.value = value
