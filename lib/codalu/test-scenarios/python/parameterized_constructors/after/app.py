import model
from model import Queue as Work, Listener

def build():
    work = Work[dict[str, model.Box[int]]](other)
    work.put({})
    box = model.Box[int](1)
    box.put(2)
    return work
