from cloud import Client
class Producer:
    def stream(self): return b'one'
class Header:
    def stream(self): return b'tag'
def upload(c: Client, header: Header, body: Producer): c.put(header, body)
