from parse import parse
def whole(): return parse(7)
def binary(): return parse("101", 2)
def invoke(args, opts): return parse(*args, **opts)
def choose(): return parse
