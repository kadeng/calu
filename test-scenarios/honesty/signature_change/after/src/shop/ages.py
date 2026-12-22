"""Ages in words."""


def age_text(seconds: float, *, ago: bool) -> str:
    """Say how long something took or how old it is.

    Args:
        ago: Whether the text ends in " ago".

    Returns:
        For example "40 s" or "12 min", with `ago` "12 min ago".
    """
    suffix = " ago" if ago else ""
    if seconds < 120:
        return f"{int(seconds)} s{suffix}"
    return f"{int(seconds // 60)} min{suffix}"
