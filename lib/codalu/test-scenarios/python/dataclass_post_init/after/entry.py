from dataclasses import dataclass as record
@record(frozen=True, init=False)
class Record:
    number: int
    def __post_init__(self): pass
class Child(Record): pass
@record(frozen=True, init=False)
class Inherited(Record): pass
@record(frozen=True)
class Own(Record):
    def __init__(self): pass
