from typing import Protocol
class Render(Protocol):
    def __call__(self, n: int) -> str:
        '''Return a fixed-width decimal representation.'''
def label(n: int, render: Render) -> str: return render(n)
