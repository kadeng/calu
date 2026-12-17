class Meter:
    @property
    def value(self) -> int: return self._value
    @value.setter
    def value(self, n: int): self._value = n
class Gauge(Meter):
    @property
    def value(self) -> int: return abs(self._value)
    @value.setter
    def value(self, n: int): self._value = max(0, n)
