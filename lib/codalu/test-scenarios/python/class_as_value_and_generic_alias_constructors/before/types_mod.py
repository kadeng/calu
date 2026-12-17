from typing import Generic, TypeVar
T = TypeVar("T")
class ChangeQueue(Generic[T]):
    def __init__(self, x=0): pass
    def push(self, item): pass
StrQueue = ChangeQueue[str]
class Mailer:
    def send(self): pass
MailerList = list[Mailer]
