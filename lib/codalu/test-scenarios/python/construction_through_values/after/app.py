from typing import Callable
class Log:
    def __init__(self): return
class Action:
    def __call__(self): return 1
class Child(Action):
    def __call__(self): return super().__call__()
def run(action: Action, make: Callable[[], Log], other):
    action()
    make()
    other()
    cls = Log
    cls()
