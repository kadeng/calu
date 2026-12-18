import json

from shop.store import Store


def export(target, record):
    """Write the record to the target."""
    target.save(record)


def backup(first, second, record):
    """Keep the record twice."""
    first.save(record)
    second.save(record)


def report(settings, record):
    """Write the record as JSON to the output the settings open."""
    out = settings.open()
    out.save(json.dumps(record))
    for attempt in range(3):
        if attempt:
            settings.wait()
        settings.log(f"attempt {attempt}")
    settings.log("written")
    out.save("")


def both(store: Store, other, record):
    """Keep the record in the store and in the other place."""
    store.save(record)
    other.save(record)
