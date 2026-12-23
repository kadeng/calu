from alt import Base
from stars import *
from typed import Client


def keep(item: Base):
    item.save()


def copy(source: Reader, target: Writer):
    source.read()
    target.write()


def notify(client: Client):
    client.send()


def again(item: Base):
    item.save()
