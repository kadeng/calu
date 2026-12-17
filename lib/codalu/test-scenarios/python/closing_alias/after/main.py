from contextlib import closing as managed
class Cursor:
    def close(self): print('flush')
class Socket:
    def close(self): pass
def read(cur: Cursor):
    with managed(cur): pass
def listen(sock: Socket):
    with managed(sock): pass
