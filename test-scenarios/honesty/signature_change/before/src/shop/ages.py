"""Ages in words."""


def age_text(seconds: float) -> str:
    """Say how long something took or how old it is.

    Returns:
        For example "40 s" or "12 min".
    """
    if seconds < 120:
        return f"{int(seconds)} s"
    return f"{int(seconds // 60)} min"
