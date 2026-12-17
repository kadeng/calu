from engine import label
from formatting import Decimal
def report(n: int): return label(n, render=Decimal())
def preview(n: int, style: Decimal): return style(n)
