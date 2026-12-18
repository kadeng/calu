from pkg import fetch
from pkg.network import fetch as from_network


def tidy(url):
    """Return the address without the spaces around it."""
    return url.strip()


def load(url):
    """Fetch the page from the network."""
    return fetch(url)


def raw(url):
    """Fetch the page from the network."""
    return from_network(url)


def idle(url):
    """Return the address."""
    return url
