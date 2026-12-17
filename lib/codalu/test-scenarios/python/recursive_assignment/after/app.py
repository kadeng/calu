

from typing import Protocol
class Sink(Protocol):
    def send(self): ...
class Writer:
    def send(self): pass
def use(sink: Sink): sink.send()
def run(writer: Writer):
    writer = writer.copy()
    use(writer)
    writer.send()
