import operator as op
from operator import attrgetter as ag, methodcaller as mc
from unittest.mock import patch as p
from shapes import Circle

def static_lookups(c: Circle, key: str):
    with p.object(Circle, "draw"):
        pass
    with p.object(Circle, attribute="draw"):
        pass
    op.methodcaller("draw")(c)
    mc("draw")(c)
    ag("title")(c)
    op.attrgetter("nested.draw")(c)

def dynamic_lookups(c: Circle, attr_name: str):
    with p.object(Circle, attr_name):
        pass
    with p.object(Circle, attribute=attr_name):
        pass
    mc(attr_name)(c)
    ag(attr_name)(c)
