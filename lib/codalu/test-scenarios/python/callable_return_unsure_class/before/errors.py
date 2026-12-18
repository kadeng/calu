class AppError(Exception):
    def __init__(self):
        """Start an application error."""


class TimeoutError(AppError):
    pass
