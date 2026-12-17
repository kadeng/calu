from api import upload_key as send
def apply(send, data): return send(data)
def sync(data): return apply(send,data)
def never_called(): send("abc")
@send
def wrapped(): pass
def configured(value=send("a")): pass
class Defaults:
    key=send("b")
