from registry import Incoming, Outgoing
inbox = Incoming()
outbox = Outgoing()
@inbox.record
def received(): pass
@outbox.record
def sent(): pass
