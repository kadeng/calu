from events import Audit, Counter, Sink
def subscribe(bus, sink: Sink): bus.add(sink.emit)
def log(bus, sink: Audit): bus.add(sink.emit)
def count(bus, sink: Counter): bus.add(sink.emit)
