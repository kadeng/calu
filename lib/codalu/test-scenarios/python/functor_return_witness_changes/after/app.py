from styles import choose
def render(value: int):
    style = choose()
    return style(value)
