from typing import Generic, TypeVar
T = TypeVar("T")
class ChangeQueue(Generic[T]):
    def __init__(self, x=0): return None
    def push(self, item): return None
StrQueue = ChangeQueue[str]
class Mailer:
    def send(self): return None
MailerList = list[Mailer]
