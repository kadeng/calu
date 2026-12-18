def fetch(url):
    """Read the page from the cache. Never touches the network."""
    return f"cache:{url}"
