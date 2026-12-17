from worker import apply, Format
FACTORIES = [Format]
def report(n: int): return apply(Format(), n)
def retain(table, style: Format): table["primary"] = style
def choose(style: Format) -> Format: return style
def execute(style: Format): return style(0)
