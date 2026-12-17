class Decimal:
    def __call__(self, n: int) -> str: return str(n)
class Debug(Decimal):
    def __call__(self, n: int) -> str: return f"[{n}]"
