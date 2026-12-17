class Mailer:
    def send(self): return 1
class Square:
    def send(self): return 2
class Job:
    def __init__(self):
        self.mail = None
    def run(self):
        return self.mail.send()
def typed_opt(x: Square | None):
    return x.send()
_client = None
def init_global():
    global _client
    _client = Mailer()
def use_global():
    return _client.send()
def use_nonlocal():
    holder = None
    def init():
        nonlocal holder
        holder = Mailer()
    init()
    return holder.send()
