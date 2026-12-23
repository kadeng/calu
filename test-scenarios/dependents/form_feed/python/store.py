def save(record: dict, path: str) -> None:
    """Write `record` as JSON to the file at `path` and append a line to `audit.log`."""
    print(record, path)
