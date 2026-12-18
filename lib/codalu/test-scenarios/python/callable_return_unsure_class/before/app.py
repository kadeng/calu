from typing import Callable

from errors import AppError
from shapes import Shape


def run(
    shape: Callable[[], Shape],
    failed: Callable[[], AppError],
    text: Callable[[], str],
):
    """Call the three values."""
    shape()
    failed()
    text()
