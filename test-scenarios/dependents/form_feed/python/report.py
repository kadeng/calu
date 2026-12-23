from store import save


# save is the callee

def export(record: dict, path: str) -> None:
    """Write `record` as JSON to the file at `path`. Writes no other file."""
    save(record, path)
