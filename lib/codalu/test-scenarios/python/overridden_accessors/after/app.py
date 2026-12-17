from model import Meter, Gauge
def poll(m: Meter): return m.value
def zero(m: Meter): m.value = 0
def calibrate(g: Gauge): g.value = 1
