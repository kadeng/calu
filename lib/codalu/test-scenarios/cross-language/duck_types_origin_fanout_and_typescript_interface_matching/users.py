from factory import open_sink
def a():
    s = open_sink()
    s.flush()
    s.close()
def b():
    s = open_sink()
    s.flush()
