from api import Label
class Plain:
    def __call__(self, value: int) -> str: return str(value)
class Currency:
    def __call__(self, value: int) -> str: return f"${value}"
def choose() -> Label: return Currency()
