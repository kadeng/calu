from errors import AppError
from shapes import Shape


class RetryTimeout(TimeoutError):
    def __init__(self):
        """Start a retry timeout."""


class Both(TimeoutError, Shape):
    pass


def is_ours(error):
    """Say whether an error is an application error."""
    return isinstance(error, AppError)
