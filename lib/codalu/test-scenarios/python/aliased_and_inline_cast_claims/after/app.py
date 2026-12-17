import typing as t
from typing import cast as mycast
from typing_extensions import cast as ext_cast

class Circle:
    def draw(self): return 2
class Square:
    def draw(self): return 0
class Holder:
    attr: Square

def aliased_mod(x):
    y = t.cast(Square, x)
    y.draw()

def aliased_from(x):
    y = mycast(Square, x)
    y.draw()

def ext_cast_call(x):
    y = ext_cast(Square, x)
    y.draw()

def inline_cast(x):
    t.cast(Square, x).draw()

def inline_kw(x):
    mycast(typ=Square, val=x).draw()

def inline_chained(x):
    mycast(Holder, x).attr.draw()

def shadowed_cast(x):
    def cast(tp, v): return v
    y = cast(Square, x)
    y.draw()
